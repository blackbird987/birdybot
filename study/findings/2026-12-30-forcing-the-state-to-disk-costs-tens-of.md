+++
id = "2026-12-30-forcing-the-state-to-disk-costs-tens-of"
title = "Forcing the state to disk costs tens of milliseconds, and up to 1.4 seconds on a busy disk"
date = "2026-12-30"
status = "stands"
question = "What does it cost to force the 4 MB state file to disk at every save, and where can that be done?"
verdict = "On this disk usually 15 to 30 ms and up to 1.4 s when it is busy, so a thread of its own does it and only the callers that must wait do."
+++
The bot renamed its state file into place without forcing it to the disk, so a
power cut could leave an empty file. The question was what forcing costs, and whether
the event loop can pay it.

Measured in a scratch folder on one nvme disk with btrfs, a made-up state of 4 MB, 40
saves per case, idle and with another program writing to the disk. Milliseconds as
usual / 95th percentile / worst:

- Whole save on the loop, before: 8 / 22 / 33 idle, 6 / 8 / 9 busy.
- With file and folder forced: 13 / 23 / 80 idle, 17 / 268 / 269 busy. Forcing only
  the file is no cheaper when busy.
- A 2 KB file is no cheaper when busy either (8 / 198 / 239): the wait is for the disk.
- Writing on the loop and only forcing in a thread still held the loop for up to 497.
- All of it in a thread, busy: on disk after 30 / 480 / 1400.

With the finished code (`python scripts/bench_state_save.py`) a save holds the caller
for 17 / 27 / 33 idle and 14 / 18 / 20 busy, which is making the JSON. A caller that
waits for the disk stands still for 35 / 47 / 53 idle and 31 / 61 / 66 busy. Other
sessions were at work during that run.

This does not establish anything for another disk or filesystem, and the state was
made up. How many saves a busy hour makes was not measured, so the total over a day is
not known. No real power cut was tried.
