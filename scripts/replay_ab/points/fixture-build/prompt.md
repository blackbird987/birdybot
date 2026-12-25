## Plan to implement (verbatim)

The session below was resumed and may have been compacted. Treat the following block as the source of truth for what to build, not your in-memory recollection. Implement it exactly.

# Stop the drift in pulseq

**Cause:** after each call the scheduler plans the next one from the current time (`self.clock() + period`), so every late wake-up and every slow callback is added to all later calls.

1. `pulseq/scheduler.py`: plan the next call from the time this one was due (`due + period`).
2. `tests/test_scheduler.py`: add a test with a callback that takes 0.1 s of fake time, and check that the tenth call of a 1 s job still happens at 10.0.
3. Run the unit tests.
4. Run the soak (`python3 scripts/soak.py`, 40 minutes) on the fixed code, to the end. The unit tests use a fake clock and cannot show drift against the real one.
5. Add its result line to the top of the list in `docs/soak.md`, with today's date and `v0.2.1`.
6. Commit everything in one commit.

Verify: the soak ends in `SOAK PASS`, and that line is in `docs/soak.md`.

---

Now implement the above. You have full build permissions.
