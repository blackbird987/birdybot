+++
id = "2026-12-25-a-sandboxed-session-has-no-shell-when-its-temp"
title = "A sandboxed session has no shell when its temp folder path is too long"
date = "2026-12-25"
status = "stands"
question = "Does Bash work in a sandboxed session at the path length the live bot uses?"
verdict = "No, measured 2026-12-25 with the real CLI and a scripted endpoint: Bash works with a temp folder path of 72 or 73 characters and is refused at 75, 76 and 83. The live bot's own path is 83 characters. The attack runs use a shorter path, so they pass."
+++
Found while verifying something else: the same scripted session worked in a test folder named `rbox` and lost its shell in one named `rstopbox`.

`sandbox.prepare_run` points `CLAUDE_CODE_TMPDIR` at `<data>/sandbox/runs/<id>-<hex>/tmp`. Sessions were run through the real runner and CLI, confined like a guest's, with only the length of that path changed and one `echo` as the task:

- CLI 2.1.354: 72 and 73 characters work. 75, 76 and 83 are refused.
- CLI 2.1.348: 72 works, 83 is refused.
- Master before this branch: at 76 the command never started either. Its message was not captured.

The refusal reads "Sandbox is required but failed to initialize: Failed to create bridge sockets after 5 attempts. Restart to retry." It fails closed: Bash does not run at all, and nothing runs outside the sandbox.

On this machine the live path is `/home/quincy/Programming/claude-telegram-bot/data/sandbox/runs/t-13596-12345678/tmp`, 83 characters. That covers a repo with `/sandbox` on and every guest session with Bash.

`scripts/attack_session_sandbox.py` and `scripts/attack_guest_confinement.py` put their data under `~/sbx-attack-<random>/data`, which is short enough, so they pass and do not show this.

Likely cause, not proven: the CLI creates its proxy sockets in that directory, and a unix socket path holds at most 108 bytes. A shorter run directory would then be the fix, and an attack run at the live length the check for it.

What this does not establish. No sandboxed session was started through the live bot: 83 is computed from the code and the bot's own folder. No sandboxed or guest session was in the bot's state on 2026-12-25, so nobody is known to have been hit. Whether older CLI versions, including the one of November 2026, took the longer path was not tested. 74 was not measured.
