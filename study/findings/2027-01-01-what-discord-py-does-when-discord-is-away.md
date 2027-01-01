+++
id = "2027-01-01-what-discord-py-does-when-discord-is-away"
title = "What discord.py does when Discord is away"
date = "2027-01-01"
status = "stands"
question = "Can a bot on discord.py 2.7.1 go on while Discord is away, and log in again on the same client when it comes back?"
verdict = "Yes. After a failed login or first connection the client is spent, but four steps make the same object good again. While Discord is away a call can take minutes, so it needs a gate of its own."
+++
Measured on discord.py 2.7.1, invented token, a server on this machine
(`scripts/_scripted_discord.py`).

**A failed first connection spends the client.** `connect()` raises `AttributeError: 'NoneType'
object has no attribute 'sequence'`, with the real cause in `__context__`, and the client is not
closed. Later drops it tries again itself, with pauses up to 17 minutes.

**To log in again on the same object:** `close()`, `clear()`, `bot.http.connector =
discord.utils.MISSING`, `await bot._async_setup_hook()`, `login()`.

- Without the connector: "Session is closed". Without the hook the login works and the client is
  deaf, so a test must wait for a delivered `on_message`.
- `clear()` drops user, guilds and views. `is_ready()` stays True after a drop.

**One call can take minutes.**

- Five tries with 1, 3, 5, 7 and 9 s between them on 500, 502, 504 and 524. A 503 is raised at once.
- A 429 sleeps its whole `retry_after`. Without a `Via` header it is raised as a ban.
- A try without an answer ends only at aiohttp's 300 s.
- A line that breaks before the answer raises `aiohttp.ServerDisconnectedError`, no `OSError`.
- Before the login a send raises `AttributeError`, after `close()` `RuntimeError`.

**The seam** is an instance attribute over `HTTPClient.request`. It survives `clear()`. Answers to a
button go another way.

**A message can go out twice.** discord.py's own `nonce` stops only its own second try. Ours can't
stop a copy of a live send, so what stands there has to be read.

With both, the app answered 0.6 to 0.7 s after a start without Discord (31 s before), and the bot was
ready 4 s after Discord came back.

What this does not establish: what the real Discord does in an outage, or any other version.
`enforce_nonce` is built as documented, not tried on the real one.
