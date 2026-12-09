+++
id = "2026-12-09-a-cpu-weight-inside-app-slice-could-not-protect"
title = "A CPU weight inside app.slice could not protect the desktop; cpu.idle on a top-level slice can"
date = "2026-12-09"
status = "stands"
question = "Why did Discord and the browsers freeze on 2026-12-09 with sessions at CPUWeight=20, and what holds them back instead?"
verdict = "Weights and cpu.idle act only between siblings. Sessions moved to a top-level claudesessions.slice with CPUWeight=idle."
+++
On 2026-12-09 Discord and both browsers froze while sessions ran, and Discord's cgroup logged 686 s of PSI cpu "full" stall. The sessions were supposed to be held back by CPUWeight=20 on app-claudesessions.slice (afac8c4 and after).

A cgroup v2 CPU weight divides CPU only between siblings. The dash nested that slice inside app.slice, so its 20 was weighed against Discord and Chrome, and app.slice as a whole still competed at 100. cpu.idle (CPUWeight=idle) gives a cgroup only spare CPU, also only between siblings, so the slice is now top-level: claudesessions.slice, no dash, keeping IOWeight=20, 19G/21G and its own 70% oomd drop-in. Because app.slice's PSI no longer contains the sessions, read_pressure also checks the slice's own PSI against its own limit. app.slice dropped to 16G/18G so the caps that cannot swap still fit in RAM (docs/design/app-slice-ceiling.md).

Priority inversion: the only lock an idle session shares with the bot is git's index.lock in a shared repo, one git command wide; the test mutex is polled with a budget and skipped. Kernel locks held by an idle task stall others only while every core is busy with non-idle work.

Also found: claude-bot.service had restarted 17,959 times. start.sh, double-clicked from Dolphin on 2026-12-07, trusted INVOCATION_ID (set by every KDE app unit), killed the service's bot and started its own. "Already running" now exits 3, which the unit does not restart on, and start.sh and relaunch.py hand over to the service whenever it is installed.

What this does not establish: that idle prevents the freeze. No contended load was replayed; the evidence is the kernel's documented semantics. An idle task reclaiming memory while starved of CPU could inflate memory PSI and get a session killed sooner; that risk is noted in the drop-in and was not measured.
