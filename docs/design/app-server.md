# The own app's server

The bot serves our own app (`app/`, `own-app.md`) to the owner's phone over
Tailscale, behind a login, read-only. Every action still happens in Discord.

- `bot/app_server/service.py`: opens and closes the port, answers `/app`.
- `tailnet.py`: this machine's Tailscale addresses and names, who may connect.
- `access.py`: pairing codes and paired devices.
- `web.py`: the HTTP side, headers and errors.
- `capture.py`: copies the bot's state on the event loop.
- `source.py`: makes one shared `World` from it in a worker.
- `model.py`: the `World`: states, families, archive, pages. Pure.
- `history.py`, `events.py`, `branches.py`, `text.py`: the readers and the filter.
- `builds.py`: keeps the served app as new as the bot.
- `scripts/test_app_server.py` with `scripts/_app_world.py`, the invented bot.

## Use

`/app pair` gives a link with a code. Open it on a device that is on the
tailnet and tap Connect. `/app devices` lists what is paired, `/app forget`
removes one. All three are owner-only and only the owner sees the answer.
`APP_PORT` in `.env` moves the port (8082), `0` turns the app off.

## Rules that must hold

1. **It never holds up the bot.** It starts in the background after Discord is
   up and stops right after `stop_event`, before the drain. Every failure is
   logged by its type and tried again. aiohttp waits 60 s for open connections
   by default, which is all of the unit's `TimeoutStopSec`, so the timeout here
   is about 2 s.
2. **It listens only while somebody could use it**: a device is paired or a code
   is open. A bot whose owner never ran `/app pair` opens nothing, and that
   includes the second machine.
3. **Only on this machine's tailnet addresses, never 0.0.0.0.** The answer of
   `tailscale ip` is checked against Tailscale's ranges before anything binds.
   Peers outside those ranges and loopback are refused, and so is a `Host` that
   is not this machine (a web page could otherwise point a name of its own at
   this address).
4. **Tailscale's identity headers are never trusted.** Without `tailscale serve`
   in front anybody can send them.
5. **Only a hash of the token is stored**, and the token goes in a header and not
   in a cookie: a cookie is shared by every port of a host, and other projects
   are served on other ports of the same name.
6. **A wrong code never voids the right one.** It is slowed down instead (10
   tries a minute for everybody together), so one bad guess does not send the
   owner back for a new code. Somebody who keeps guessing can still hold up
   pairing. That is accepted, because only the tailnet reaches the port.
7. **A device file that cannot be read lets nobody in**, and nothing overwrites
   it. The log says so once, and the file is tried again every half minute.
8. **Code and token never reach a log**: not `bot.log`, not the event log. The
   access log is off, because the addresses hold thread ids.
9. **Bot state is copied on the event loop, in one step without an await**
   (`capture.take`). `live_state.snapshot` and `replay_queue.read_queue` are not
   safe in a worker. Everything after the copy runs in two threads of the
   server's own and gets only the copy.
10. **The event log is opened read-only.** Events, gaps, `removed` rows and the
    newest id come from one read transaction, so an event written meanwhile is
    in this answer or the next, never in neither.
11. **Text is redacted first and cut after.** The other way round half a key can
    stay. Bodies from the log are filtered again on the way out, for a key the
    bot learned about later. Error texts from old history lines are not sent,
    because those were cut first.
12. **Only GET, except the pairing.** No CORS headers. The policy in `HEADERS`
    allows this server and nothing else. The browser check of 2026-12-23 found no
    violation with `style-src 'self'`, so there was no reason to widen it.
13. **Two harnesses, one set of answers.** `test_app_server.py --write` puts what
    the server says about the invented bot in `app/contract/server-answers.json`.
    That harness fails when the file is out of date, and
    `app/contract/server.test.ts` holds the same file against the schema and the
    app's own grouping. Do not edit the file by hand.

## What a session's state is

In this order, the first that fits (`World._find_state`):

1. it runs, or its start waits for a place or for usage: `running`, `queued`
2. something in it needs the owner (`waiting.collect`): `waiting`
3. its newest run failed or was stopped: `failed`, `killed`
4. it answered less than 48 hours ago: `your_turn`
5. it has an end card, or its last word in the log is that it closed: `closed`
6. it has a run on record: `completed`
7. nothing is known: `unknown`, shown as "No record"

`waiting` is only given when there is an item for it, and an item is dropped when
it disagrees with the state of its session. So the lists and the rows cannot say
different things. A spawned child that asks its parent has no item: the parent
answers it, not the owner. `unknown` counts as done in a family and must never
be shown as completed (191 of 4,021 threads on 2026-12-23).

## Archive and pages

What is active follows `groupSessions` and `isFamilyActive` in
`app/src/lib/sessions.ts`, and everything else is the archive. Change one and
change the other: the shared answers catch it. A cursor is a time plus an id, not
an offset, so a session that moves while somebody scrolls is not shown twice and
hides no other.

**Rounds are a heuristic.** Which spawn wave a member belongs to is only known
for threads that recorded it (`spawn_dispatched_thread_ids`). For the rest, more
than 60 seconds between two siblings starts a new round.

**Merged branches** come from the last 50 bot merges in git, joined to a session
by the instance id in the subject. History loses the branch name after a merge.
What has no known session is left out.

## The app's build

A build remembers the tree hash of `HEAD:app` it was made from. When the port
opens or `/app pair` runs and that is not the committed `app/`, one build starts
in the background, from `git archive` and not from the working folder. If it
fails the old one stays and `/app devices` says so. A new `app/` therefore needs
a merge and a restart, nothing else.

## Checking it by hand

```bash
python scripts/app_build.py --from-head --out /tmp/app-check
python scripts/test_app_server.py --serve 8092 --grow --app-dir /tmp/app-check
```

Serves the invented bot on 127.0.0.1 and prints a pairing link. `--grow` lets one
thread get new events. Stop it with Ctrl+C or `kill -TERM`.

Measured on a copy of the live data (2026-12-23, 4,021 threads, 34 projects, a
history of 25 MB): home took 0.9 s the first time and 0.2 s after that, 9 KB
packed. A project took 0.4 s at most, a thread about 0.1 s. Copying the state
took 21 to 53 ms on the event loop, and the loop never waited longer than 63 ms.

## Known limits

- No https, because nothing is in front of the port. The tailnet encrypts the
  traffic, but the browser gives a plain http page no service worker, push or
  microphone. Changing `tailscale serve` needs root on this machine. When https
  comes the address changes, and every device has to pair again.
- Conversations start on 2026-12-22, when the event log did. Older sessions show
  their last line and a link to Discord.
- A stopped run shows the result before it once its instance is pruned, because
  history has no line for a stopped run.
- A run that a crash cut off has no end in the log. The app takes what runs from
  the live state alone and shows the rest as interrupted, or as done when an
  answer came after it.
- Pinning is not there yet: `pinned` is always false.
