+++
id = "2026-12-28-killing-the-parent-of-an-orphan-process-can-end"
title = "Killing the parent of an orphan process can end the whole desktop"
date = "2026-12-28"
status = "stands"
question = "What stopped the desktop, the bot and every session on 28 December 2026, and what keeps it from happening again?"
verdict = "Most likely a session that killed the parents of its own test processes: an orphan's parent is systemd --user, which ends the whole session on a TERM. The sender was not logged. A guard on kill, a stop order and going on after a restart are in place, and no real logout was tried."
+++
At 18:01:57.7 a session cleaned up after a test: for every process that `pgrep -f` found it
looked up the parent and killed that too. Six tenths of a second later the user's
`systemd --user` started exit.target, with no stop from pid 1 or logind before it, and
everything it runs went down. systemd(1) says a user manager does that on SIGTERM. Checked:
the parent of an orphaned `sleep` on this machine is `systemd --user`.

Eleven session scopes were told to stop at 18:01:58.66, the bot at 18:01:58.74, and it
noticed at 18:01:59.16. It had nine runs at work, logged exit 143 for five of them and took
that for a failure, which clears a chain, so nothing went on after the start.

Measured with throwaway units in one slice: a scope next to a service gets its signal
together with that service. With `Before=<the service>` it gets it when the service has
stopped, two seconds later for one that took two seconds.

Measured in the real CLI (2.1.354), in a process namespace of its own with stand-ins: the
guard on `kill` refuses that same loop, `xargs kill` on an orphan's parent and a wide
`pkill -f`, and lets `kill $!` through.

What was built: `docs/design/kill-guard.md` (the check on a command's text has its own
record, `2026-12-28-a-guard-on-killing-systemd-hardly-stops-ordinary`), the stop order in
`docs/design/oomd-session-scopes.md`, and `docs/design/drain-queue.md`.

What this does not establish: that the loop was the sender, because no log line names it.
exit.target also started on six other moments in December that nobody looked into. No real
logout or shutdown was tried, only single units. The guard does not see Python's `os.kill`, the
`kill` inside `sh` or a program called by its full path, so another accident of this kind is still possible.
