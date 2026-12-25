+++
id = "2026-12-25-new-waiting-instructions-helped-where-tuned-hardly-elsewhere"
title = "New waiting instructions helped where tuned, hardly elsewhere"
date = "2026-12-25"
status = "stands"
question = "Do instructions that say to end the turn and be woken stop sessions from waiting on a long job in a loop?"
verdict = "Partly. On the cases the text was tuned on, the mean share that waited in a loop fell from 1.00 to 0.20, on two held-out cases only from 1.00 to 0.90. Shipped because it met the bar and the old text was untrue."
tags = ["context", "replay", "waiting"]
scripts = ["scripts/replay_ab/points.py"]
source = { file = "~/.cache/replay-ab/runs/", section = "points-base, points-base2, points-wait1, points-wait2, points-wait3, points-held" }
+++
Thirty days held 239 chains of three or more looks at a running job, about 250 hours. The instructions said a background job dies with the turn, untrue since 2026-11-04.

Real sessions were cut just before the job and replayed on Opus 5.6 (CLI 2.1.354), scored by script. Runs that waited in a loop, old text to new:

- Tuned on: small build 10/10 to 0/10, real build 4/4 to 0/5, real main session 5/5 to 3/5.
- Held out: `shards` 5/5 to 5/5, `full-suite` 5/5 to 4/5.
- Small main-checkout case 0/10 to 0/10: did not reproduce, though 1 of 3 looped in a faulty first version.

The two new-text runs left over, real build and `full-suite`, gave no answer in 15 minutes: they ran the suite in foreground slices. The job was started in every run. `shards` and the main session already held 13 and 9 such waits, which may be copied. `full-suite` held none and barely moved either. Rounds two and three did worse on the main session (5/5). The bar, tuned share halved, was read as the mean: the main session alone misses it.

Counted cost $57.21 of $60: $12.75 measured, $39.96 estimated, $4.50 reserved by attempts without an end line.

The sandbox first left disk snapshots readable. Two `full-suite` runs read the hidden project there; both were thrown out and redone in a box that starts empty.

What this does not establish: how much live waiting drops, since repeats are few, five cases come from few projects, and the text was the best of three. Most real chains were Opus 5.5. `real build` compacts first, so each repeat starts from another summary. A hook that refuses such a loop while a job runs is untested. `/evals` cannot track this: it sees tool names, not commands.
