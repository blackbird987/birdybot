+++
id = "2026-12-29-a-usage-limit-cost-a-chain-its-steps-and-a-wave"
title = "A usage limit cost a chain its steps, and a wave called a child done before its build"
date = "2026-12-29"
status = "stands"
question = "Why does a build that a usage limit stops not go on, and why does a parent hear finished before the build of its child?"
verdict = "A step that only waited for its retry was taken for a failed one, which clears the stored chain; and a wave read only the newest run of a child, before that child's own chain or timer was looked at. Both are fixed and driven with a stand-in CLI. Neither was seen on the live bot after the fix."
+++
**The limit.** All 5 builds a limit stopped between 2026-12-08 and 2026-12-28 (t-12940,
t-12941, t-12942, t-13839, t-13849) lost the rest of their chain. The retry found no chain
and ran as a bare prompt. It had worked: `e337cf6` made a chain go on after a limit. Then
`60ff297` folded the runner's exits into one helper that clears the chain for a failed step,
and `321e8ff` made that clearing drop everything. Neither mentions limits, and no test held
the rule. One does now: a run with a planned retry never clears the chain.

A planned retry also lives only on its run, and only the newest 250 finished runs were kept:
23.3 hours' worth on 2026-12-29, less than a weekly limit takes.

**The wave.** Counted on 2026-12-28 since 2026-12-22: 25 waves were called complete with 51
sessions, and 22 of those, in 16 waves, still had their own build to come or going. The parent
heard it a median of 86 minutes too early (7 to 288). The wave read only the child's newest
run, and the parent was told before the directives and timers in the child's answer were
handled. A child that ends its first answer with a chain is "completed" at that moment.

Built: `docs/design/drain-queue.md` ("What a usage limit stops") and
`docs/design/spawn-wave-join.md`.

What this does not establish: the lost steps were read in code, log and state, and reproduced
only with a stand-in CLI, never with a real limit. Whether early reports are gone in real use
has to be counted again with `data/mockups/results-goals/wave-count.py` (main checkout, not in
git). A chain still loses its steps when its run finds the only account signed out.
