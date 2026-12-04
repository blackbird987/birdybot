+++
id = "2026-11-04-does-a-fresh-one-pass-plan-check-catch-real"
title = "Does a fresh one-pass plan check catch real defects at a cost worth paying"
date = "2026-11-04"
status = "stands"
question = "Does a fresh one-pass plan check catch real defects at a cost worth paying?"
verdict = "Yes, it clears the bar: 18 of 20 sampled chains with accepted revisions named a real defect in the code. But the 8000-character cap threw away half of the accepted revisions before the build."
+++
Bar, written 2026-11-04 before the first run: check accepted revisions against the code at that commit, and turn PLAN_CHECK_ENABLED off if fewer than 1 in 5 checked chains has a real catch (checked = clean, revised or kept). Acceptance alone is not evidence.

Data, 2026-11-05 to 2026-12-04, data/plan_checks.jsonl: 440 rows, 425 checked (148 clean, 136 revised, 141 kept). 274 checked chains had at least one accepted revision. Authors accepted 476 and rejected 2.

A seeded sample (20261204) of 20 such chains, 10 revised and 10 kept, 30 accepted titles, was checked against each repo at the last commit before the check. 18 chains had a real defect. One "missing" item sat in the part of an 8000-character plan the reviewer never saw. One was a changelog gap the plan's own lint step would have caught. Scaled to the 274, that is about 245 of 425 chains. Counting only revisions that reached the build, it is about 122 (29%). Both are above 85.

139 of the 274 were kept because the revised plan was over 8000 characters, and the thread said "Building the plan as written". Several input plans had already been cut at 8000 too.

Reviewer cost was $482 over 426 runs (median $0.89). The author_cost field (median $19.58) looks like whole-session cost and is not a per-run figure.

data/missed.jsonl has 1 mark (frp-site, 2026-11-25), 35 minutes after a check in that thread whose 3 accepted revisions the cap dropped. It has no kind or note.

What this does not establish. The verdicts come from one model reader per shard, with no second reader. It does not show these defects would have survived build, review and verify. A sample of 20 gives no tight rate. Clean results' misses are unknown.
