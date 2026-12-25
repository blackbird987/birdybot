"""The own app's server: the owner's sessions on their own phone.

It runs inside the bot, listens only on this machine's Tailscale address and
only while a device is paired or a pairing code is open. Besides reading it can
send a message to a session, pick one of the answers a session offers, start a
session in any project, set a session's mode, effort and model, put one off,
merge or discard a session's branch, and stop a run. All of it goes to the
Discord layer through ``inbox``. Everything else the owner wants done still goes
through Discord.

- ``access``: pairing codes and the devices that got in
- ``tailnet``: this machine's own addresses and names
- ``capture``: plain copies of the bot's state, made on the event loop
- ``history``, ``events`` and ``branches``: read-only readers of history.jsonl,
  events.db and git
- ``text``: one line of somebody's text, without keys
- ``model``: what the app shows, worked out from all that
- ``live_page``: what a project itself puts out, from the files it writes
- ``source``: runs the readers and the model in a worker, once for everybody
- ``inbox``: what is needed from whoever takes a message in
- ``web``: the HTTP side
- ``builds``: keeps the served app as new as the bot
- ``service``: starts and stops all of it

Design note: ``docs/design/app-server.md``. Harness:
``python scripts/test_app_server.py``.
"""
