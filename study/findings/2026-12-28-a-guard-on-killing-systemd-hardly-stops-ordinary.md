+++
id = "2026-12-28-a-guard-on-killing-systemd-hardly-stops-ordinary"
title = "A guard on killing systemd hardly stops ordinary cleanup"
date = "2026-12-28"
status = "stands"
question = "Can the Bash guard refuse commands that kill the user's systemd manager without blocking ordinary cleanup?"
verdict = "Yes, on past commands. Of 3150 real ones that mention a kill or a parent pid it refuses 2, and both killed a looked-up parent pid."
+++
On 2026-12-28 a build session killed the parents of some leftover test processes.
What had started them was gone, so the parent was `systemd --user`, and the desktop,
the bot and every session stopped (the incident record is in The-Citadel,
`2026-12-28-killing-an-orphan-s-parent-closed-the-whole`). A guard is only worth
having when it leaves ordinary cleanup alone.

The check (`_kills_manager` in `bot/claude/hooks/worktree_guard.py`) reads the command as
shell and follows a looked-up parent pid to `kill`. It was run as a function, on text
only, over every unique Bash command in this machine's session transcripts that mentions
a kill, a parent pid, `terminate-` or `--user exit`: 3150 commands, from 2412 of 2737
files (those over 60 MB were skipped). It refused 2: the command of the incident, and an
earlier one that looked up the parent of a pid and killed it. Both are what it is for,
so there was no false block. 46 commands name a parent pid and a kill and pass. All of
them were read, and all were fine to run.

A plain search for the words would not do. Commit messages, notes and searches that
quote `kill $PPID` are common here, and so is finding orphans by their parent pid and
then killing them by their own.

What this does not establish: that nothing gets past it. It does not see a kill inside a
script file, in text fed to a shell, or in Python and other code, nor commands given to
the Monitor tool. Runs on the API key fallback load no hooks, and Claude sessions outside
the bot do not have it. The commands are from one machine and mostly from the same few
projects, and the check was tuned with them in view, so the rate on other work can be
higher.
