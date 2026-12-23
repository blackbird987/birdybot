"""The own app's server: the owner's sessions, read-only, on their own phone.

It runs inside the bot, listens only on this machine's Tailscale address and
only while a device is paired or a pairing code is open. Nothing in here can
start, stop or answer anything: what the owner wants done still goes through
Discord.

- ``access``: pairing codes and the devices that got in
- ``tailnet``: this machine's own addresses and names
- ``capture``: plain copies of the bot's state, made on the event loop
- ``history`` and ``events``: read-only readers of history.jsonl and events.db
- ``model``: what the app shows, worked out from those copies
- ``web``: the HTTP side
- ``builds``: keeps the served app as new as the bot
- ``service``: starts and stops all of it

Design note: ``docs/design/app-server.md``. Harness:
``python scripts/test_app_server.py``.
"""
