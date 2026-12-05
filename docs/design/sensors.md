# Computational Sensors (`.claude/sensors.json`)

Chains run a deterministic sensor step (build → **sensors** → review_code → …)
that executes fast checks in the build worktree and feeds raw tool output back
to the build session for self-fixing (`bot/engine/sensors.py`).

- Auto-detection per stack: `dotnet build` (C#), ruff critical-errors-only
  (Python, only if installed — syntax errors/undefined names, not style),
  `npx tsc --noEmit` (tsconfig present). No stack/tools → step skips silently.
- Per-repo override in the main repo (not the worktree), replaces auto-detect:
  ```json
  {
    "sensors": [
      {"name": "ruff", "command": "ruff check .", "blocking": true, "timeout_s": 180}
    ],
    "policy": "block",
    "max_fix_rounds": 2
  }
  ```
- `policy`: `block` (default — persistent failures halt the chain via
  needs_input, like verify-fail) or `warn` (post failures, advance anyway).
- Sits alongside the other per-repo config files: `.claude/test.json`
  (verify policy + diagnostics) and `.claude/workflow.json` (merge autonomy).
- `"blocking": false` on a sensor means warn only: it never counts as a failure,
  so it cannot start a fix session or halt a chain under either policy. Its output
  goes in the notice the user sees (`SensorReport.notice`), not in the fix prompt.
- A worktree with `study/config.toml` also gets a `study check` sensor, always
  non-blocking and added outside the auto-detect branch, so `sensors.json` does
  not replace it. It runs the repo's own `tools/study/check.py` when there is one,
  otherwise the shared tool (`docs/design/findings.md`). It looks in the worktree,
  not the main repo, so one forked before the study folder existed skips quietly.

## The test suite as a sensor

A repo whose main-checkout `.claude/test.json` names a suite command gets a
`tests` sensor, run last, after every other sensor:

```json
{"test": "pytest -q", "test_gate": "block", "test_timeout_s": 600}
```

- The command is a top-level `"test"` string, or `harnesses.all` when there is
  no `"test"`. Single harnesses are never run as the suite. No command, no sensor.
- `test_gate`: `"block"` makes a red suite a normal blocking failure (fix
  rounds, then a halt). Anything else, or nothing, warns: the output shows in
  the notice and the chain goes on. A repo opts in; nobody is blocked by surprise.
- `test_timeout_s` defaults to 600. A sensors.json sensor named `tests` wins
  and the test.json one is not added.
- It is not an auto sensor, so a missing interpreter is a failure, not a quiet
  skip. Its skips (lock busy, budget gone) show as `tests skipped: <reason>`
  in the summary line, and a skip never fails the report.
- **Lock.** It takes the same per-repo lock the sessions' test hook uses
  (`.worktrees/.test-mutex/`, `bot/claude/hooks/test_mutex.py`), waiting up to
  5 minutes without blocking the event loop, and skips when it cannot get it.
  The wait comes out of the sensor budget. `TEST_MUTEX_ENABLED` and
  `parallel.json` `"test_mutex": false` turn the lock off for both.
- **Scope.** With systemd user scopes it runs inside its own scope under the
  instance's id, so a runaway suite hits its own memory ceiling instead of
  the bot's. Either way it runs in its own process group, and a timeout kills
  that whole group.

## Proof: did the new tests fail before the change?

After the sensors, `steps._test_proof_line` runs `bot/engine/test_proof.py`
on the build's work (committed, uncommitted and untracked, against the merge
base with the chain's target branch). Each new or changed test file runs on
the branch, then on the base with the branch's test, and for an edited test,
its old version on the new code. Everything runs in scratch copies under
`data/proof-scratch/`; the worktree is never written to, and `PYTHONPATH`
points at the copy so the base run cannot import the branch's code.

Labels, worst first: **weakened** (an edited test whose old version fails on
the new code), **proven** (fails before, passes after), **interface only**
(fails before only on a missing import or name), **unproven** (passes before,
fails after, or no tests changed), **not supported** (only non-Python tests
changed), **could not check** (no git, no interpreter, tree too big). At most
20 files, 120s each, `TEST_PROOF_BUDGET_SECS` (300) overall; files past the
budget are counted as not checked, and files past the cap are counted in the
notice. Pytest files need pytest in that interpreter: without it they are
left out and the notice says so, rather than every one "failing before" on
the missing module.

The line is advisory and never blocks. It shows when test.json names a
suite command (warn or block) or the branch touched tests, and every run
that found a base appends a row to `data/test_proof.jsonl` for the
escaped-bug report. Sandboxed sessions skip the sensors step, so they get
no proof either. The interface split is
shared with `scripts/replay_ab/score.py`. Harness: `scripts/test_test_gate.py`.
