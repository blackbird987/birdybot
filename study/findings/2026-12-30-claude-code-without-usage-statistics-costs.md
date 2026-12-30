+++
id = "2026-12-30-claude-code-without-usage-statistics-costs"
title = "Claude Code without usage statistics costs nothing and shows the mail connector's tools"
date = "2026-12-30"
status = "stands"
question = "What changes for a session when Claude Code's statistics and crash reports are off?"
verdict = "Datadog is no longer contacted, and tokens and the 1 hour cache stay the same. The Gmail, Calendar and Drive connectors go from needing a sign-in to connected, sending mail included, so the three sending tools are denied in every mode."
+++
Measured on 2026-12-30 with CLI 2.1.354 on one machine and one account. "Off" is
`DISABLE_TELEMETRY=1` with `DISABLE_ERROR_REPORTING=1`, which `bot/config.py` now sets
for everything the bot starts. Each run was `claude -p` with a one-word answer.

- **Hosts.** A proxy that logs only host names, one run each: on, `api.anthropic.com` 9
  and `http-intake.logs.us5.datadoghq.com` 1. Off, `api.anthropic.com` 7 and no Datadog.
- **Tokens and cache.** Opus in plan mode, 2 runs on and 3 off: 19,890 to 19,919 tokens written, all in the 1 hour bucket,
  and 11,909 read in each.
- **With `--tools ""` it does differ:** 73,307 tokens on and 125,636 off, 2 runs each,
  because nothing defers the connectors' tools then. The bot's own calls with an empty
  tool list also pass `--strict-mcp-config`, so they load no connectors.
- **Tools.** 186 on, 236 off. Off adds `WebFetch` as a direct tool and about 50 tools of
  the claude.ai Gmail, Calendar and Drive connectors, which say "connected" instead of
  "needs-auth". It loses four small
  tools, the `web-fetch` agent and two skills.
- **The mail block.** In build mode the changed code gave 233 tools, and 236 without the
  denied list. The difference is `send_message`, `reply` and `forward` of Gmail. Drafting stayed.
- **Any value opts out,** "0" and "false" too, per Anthropic's documentation. An empty one
  does not.

What this does not establish: which statistics Anthropic itself still receives, because
those would go to `api.anthropic.com` like the model calls and only host names were
logged. Off also means that the CLI runs on default feature values, and whether answers
are any better or worse with those was not compared. No connector tool was called, so
whether they really work is unknown.
Calendar and Drive tools that change things are not denied. Check again on a CLI upgrade.
