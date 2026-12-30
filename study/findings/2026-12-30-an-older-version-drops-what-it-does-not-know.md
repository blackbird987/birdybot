+++
id = "2026-12-30-an-older-version-drops-what-it-does-not-know"
title = "An older version drops what it does not know, except next to the forum map"
date = "2026-12-30"
status = "stands"
question = "Where can new state live so that going back a version does not lose it?"
verdict = "Not as a field on ThreadInfo and not as a new top-level key. An extra key next to forum_projects in the Discord part, or in a snooze record, survives."
+++
Since v0.102.72 the bot can go back a version by itself, so an older version may read and
write a state file the newer one made. This was tried with the code of v0.102.71 and
v0.102.72 on an invented state, on 2026-12-30: load it, change one thing, save it, look at
what is left.

- **Lost:** an unknown key at the top level of `state.json`, and an unknown field on a
  thread (`ThreadInfo`). The older version reads the fields it knows and writes only those.
- **Kept:** an extra key next to `forum_projects` in `platform_state["discord"]`, and an extra
  key in a record of `snoozes`. Those are carried as they are.

So what the owner decides about a session (closed, pinned, its name, a close that waits for
Undo) is in `owner_marks` and `closings` next to the forum map, with
`bot/engine/owner_marks.py` as the only reader and writer. `scripts/test_owner_marks.py` does
the round trip with the real code of v0.102.72 on every run.

What this does not establish: that versions before v0.102.71 keep those keys, or that an older
version acts on them. It does not: while it runs, closed sessions are back in the list.
