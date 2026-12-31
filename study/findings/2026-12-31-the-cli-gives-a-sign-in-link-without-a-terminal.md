+++
id = "2026-12-31-the-cli-gives-a-sign-in-link-without-a-terminal"
title = "The CLI gives a sign-in link without a terminal, and waits for the code"
date = "2026-12-31"
status = "stands"
question = "Can the bot sign a Claude account in with nobody at the PC, and does that need a pseudo terminal?"
verdict = "No terminal is needed to get the link: with pipes for its input and output the CLI prints it and waits for a code. That it takes a code the same way is only shown with a stand-in."
+++
What was asked: the owner can only sign in to a Claude account at the PC, and is often away from
it. The CLI does the sign-in, so the question was whether the bot can run it for them, or whether
it needs a pseudo terminal or a screen for that.

What was done: `claude auth login --claudeai`, version 2.1.354, in an empty temporary folder as
HOME and as `CLAUDE_CONFIG_DIR`, with no terminal, no display and `BROWSER=/bin/true`. It printed
"Opening browser to sign in", then a link on `claude.ai` with the path `/oauth/authorize`, then
"Paste code here if prompted >", and waited. With its input at the end it waited just the same,
until it was stopped, so the caller has to set a limit. Until then it wrote only `.claude.json` and
a backup of it, and no credentials. So `bot/services/account_login.py` uses plain pipes.

What this does not establish: the real CLI was never given a code, right or wrong. That it reads
one from a pipe, what it says about a wrong one and what it writes afterwards is only what
`scripts/test_account_login.py` assumes with a stand-in. The first real sign-in from the app shows
it. A newer CLI can word its lines differently: the bot looks for the link itself, but it takes a
second "Paste code here" as "that code was refused". Without those words a wrong code ends as "no
answer" after a minute, and nothing is changed either way.
