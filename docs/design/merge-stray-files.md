# Stray files in the way of a merge

A merge writes into the main repo's working tree. When that tree holds an
untracked file at a path the branch adds, git refuses the whole merge. It does
so even when the file is identical, which is the common case: somebody copied a
file out of a build worktree to look at it. The bot moves such files out of the
way and merges again, and never loses what was in them.

Code: `bot/claude/runner/stray_files.py` (`StrayFiles`), driven by
`git_merge._merge_or_abort`. Harness: `scripts/test_merge_stray_files.py`.

## Rules that must not drift

- **All or nothing.** Every name git lists is checked before the first move:
  a plain relative path, present, not tracked, not a real folder, no symlinked
  parent folder. One bad name means nothing moves and the merge stays refused.
- **Outside the repo.** Files go to
  `MERGE_ASIDE_DIR/<repo>/<date>_<time>-<instance id>/<relative path>`, a fresh
  folder with mode 0700. Not under `data/`, which is inside the bot's own repo,
  and not in `VAULT_DIR`, which holds secrets. A folder inside the repo being
  merged is refused.
- **One retry,** through the full path including auto-resolve, because git
  reports a content conflict only once the stray files are gone.
- **Abort first, then put back.** `git merge --abort` could otherwise trip over
  or remove the files. This also holds for an unexpected exception (the
  `finally` in `_merge_branch_sync`).
- **Never overwrite, never delete a difference.** A file goes back only to a
  path that is free. After a merge that landed, a copy is removed only when
  type, exec bit and bytes (or link target) match the merged file. A copy that
  could not be compared is kept.
- **No half files.** When the folder is on another disk, a move is a copy and
  then a delete. A copy that dies midway is removed again (`_move`), in either
  direction, so the only file left is the whole one and the note is true.

## What the user sees

`StrayFiles.note()` writes the lines. The folder comes before the names,
because every reader clips from the end: the end card per line, and
`resolver._merge_context_prefix` at 400 characters. A line never starts with a
backtick, which `recap.split_merge_notes` would fold into the line above, and
must not match that module's problem or noise patterns: moved files are
information, not an open item.

The note is part of the runner's message, on success and on failure. An
unattended merge (chain, Done, scheduled, fleet ship) only logs that message, so
a failed one also leaves the note in `_last_merge_failure_note`, next to the
failure kind. `steps._merge_failure_text` puts it above the banner, both in the
post and in the stored pending merge, and a failed retry refreshes the stored
text. It is set for every kind: a real conflict can also leave a copy that could
not go back. It is cleared at the start of each attempt, including before the
sandbox check, which can refuse without reaching the merge.

`MERGE_FAIL_STRAY_FILES` is set only when the final refusal is about untracked
files. The resolver refuses that kind: it works inside the build worktree and
cannot reach a file in the main repo.

## Measured on git 2.56.1, with LC_ALL=C

- The refusal is a header, one `\t<name>` line per file, then `Please move or
  remove them before you merge.` There is no MERGE_HEAD afterwards. With
  `advice.commitBeforeMerge` off that last line is a blank one instead.
- Names are raw and never quoted, and relative to the top of the repo even from
  a subfolder. Hence the split on newline plus tab, `surrogateescape`, and
  resolving from `git_toplevel`.
- A symlink is named itself. With a symlinked parent `d`, git names `d`, not
  `d/n`. A stray file `d` where the branch has `d/n` is named `d`.

## Known limits

- **A gitignored file at such a path is overwritten without a word.** Git does
  not count it as in the way, and `--no-overwrite-ignore` does not change that
  for this merge. The bot never hears of it.
- A stray folder where the branch adds a file gives a different error
  (`Updating the following directories would lose untracked files in them:`).
  It stays refused and untouched, and the failure names the folder.
- The fast-forward to origin before the merge can hit the same refusal. It
  already reports itself, and the merge goes on against the local state.
- Kept copies are never cleaned up.
