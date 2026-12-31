# Weekly brake: the last part of the week is for the owner

Near the weekly usage limit, new work that nobody is waiting for waits. The last
`USAGE_BRAKE_RESERVE_PCT` (10) percent of the week stays for the owner's own messages.

Code: `bot/engine/usage_brake.py`, `UNATTENDED_SOURCES` in `bot/platform/base.py`,
`Instance.unattended`, the `brake` lane in `bot/replay_queue.py`, `/brake`.
Harness: `python scripts/test_usage_brake.py`.

## What it never does

- It never holds a typed message, a tap, or a step of a chain that already runs, and it
  never stops a chain midway.
- It never changes how many sessions run at once. It is asked at each start point, not
  in admission (`_await_usage_headroom`) and not in `refuse_if_over_budget`. Every
  session passes those two, so a check there would hold the owner too.
- It never refreshes an account token. It reads the figures `plan_usage` already has.

## The rule (`decide`)

An account is **spent** only when all of this holds:

- it has a weekly figure, at most `USAGE_BRAKE_MAX_READING_AGE_SECS` (10 minutes) old;
- the figure is at or over 100 minus the reserve;
- its weekly reset is known, and more than `USAGE_BRAKE_RELEASE_HOURS` (12) away.

The brake holds only when there is at least one usable account and **every** usable one
is spent. Signed-out and expired accounts without a fresh figure have no say, because
nothing can start on them. Per-model limits and runner cooldowns are not looked at.

**Everything else is open.** No reading, a failed or old one, no reset time, an
exception: the start goes ahead. A reset time that has passed counts as 0% used.

The age bound is what makes a reset pressed by hand safe. `plan_usage` serves its last
good figure for up to three hours, and after such a reset that figure is wrong. Here it
stops counting within ten minutes. The bound is longer than the five minutes a failed
read is cached, so one failure does not open the brake.

The last 12 hours are open because a reserve nobody uses before the reset is lost.

`holding_now` answers from the last evaluation for code that cannot await. The autonomy
loop makes a new one every minute, and one older than three minutes means open. Just
after a boot there is none yet, which also means open.

## Attended or unattended

**Attended:** a typed message, a tap, and a chain the person approved in that thread.
**Unattended:** everything in `UNATTENDED_SOURCES`. A spawned child and a wake are
unattended even inside a wave the owner approved.

- **A new `source=` value must be classified**, in that set or in the harness's list of
  attended ones. The harness scans the code and fails on one it does not know. The
  default, `system`, is attended.
- `callback_resume` is the owner's Resume parent tap and `wave_resume` is the bot doing
  the same by itself. They were one source before. Do not merge them again.
- **`cooldown` says nothing by itself.** `Instance.unattended` is saved with the run and
  a retry inherits it. A tapped retry clears it. A record without the field is attended.
- **Run now makes a held turn attended** (`RequestContext.owner_started`), so nothing it
  starts later is held because of where it came from. The own app has the same tap, also
  for a wake or a watch that is not due yet: it is saved on the wake
  (`Schedule.owner_started`), because the scheduler starts it on its next tick. For a held
  start the card in Discord and the app call one function (`taps.held_start`).
- Chain steps do not carry the mark. A run that a chain waits for after a usage limit is
  recognised by that chain (`store.chain_waiting_for`, asked by run, because a reviewer has
  a session of its own), and goes on.

## Start points, and what brings each one back

- **Schedules and wakes:** stay due. The first scheduler tick after the brake lifts runs
  them, once, however many rounds were missed.
- **Automatic retry after a usage limit:** stays parked. The cooldown loop asks again
  each pass, before it picks one, so a held retry never blocks an attended one.
- **Spawned child, a parent's reply to a child, the parent's next turn after a wave, a
  chain started by an unattended turn:** the `brake` lane of the queue file.
- **Checks after a deploy** (`fleet_verify`): the set stays in the fleet's pending state
  with `held: true`, and `fleet.release_held_verifies` sends it.
- **Ship sweep and weekly prompt review:** skipped, and still due next time.
- **Idle judge and auto-fix:** this round is dropped. The judge's commits stay unjudged,
  so a later idle picks them up. A dropped auto-fix says so in The Ark and does not use
  up the attempt.
- **An unattended turn a reboot left waiting** (drain lane) waits too. A restart is no
  way past the brake.

`/bg`, `/stepback`, `/promptreview`, Run once and a scheduled merge are never held. Any
new way to start work by itself needs a line here and a check in the harness.

## Release

- One entry per `COOLDOWN_RETRY_STAGGER_SECS`, only with a free slot, after the restart
  and usage entries. A lifted brake must not start everything at once.
- **While the brake holds, its entries are left out of the choice entirely**, so one
  never stands in front of a typed message in the same thread. Their `run_at` means
  nothing.
- **The fleet release takes only flagged sets.** A set without `held` may belong to a
  deploy that is still running, and sending it early would check the old version. A new
  ship to the same repo clears the flag, because that deploy sends the merged set.
- A held chain is dropped, with a line in its thread, when the turn that asked for it is
  gone, a newer chain ran, or the session was built since. A hold can last days.
- A held spawn starts without the priming pass, like a direct one.
- An entry that cannot be saved starts at once. An early start beats a lost one.

What it does to a spawn wave is in `docs/design/spawn-wave-join.md`.

## Control and notices

`/brake` (owner only): empty shows the state and what waits, `0` to `50` sets the
reserve, `off` switches it off until the weekly reset (the latest one known over the
accounts, else seven days), `on` switches it back on. All of it is in `platform_state`
under `usage_brake` and needs no reboot. 50 is the most, because a larger reserve would
hold work for most of the week. `USAGE_BRAKE_ENABLED=0` removes it altogether.

Settings in the app sets the same three. `/brake off` asks for the figures first, up to 8 seconds
per account. The app does not wait for a network behind a tap: `switch_off_by` goes by the last
reading the bot has. When that has no reset to go by, off means seven days, which can be past the
reset. `off_guess` in the state keeps the end that was such a guess, and the app says so next to
the date. A new amount while it is off turns it on, as `/brake 10` does. What waits is counted
once, in `waiting_now`; Discord makes links of it and the app words.

The note on a thread that its held start went or was cancelled is saved with
`save_forum_map`. A bare `store.save()` writes the forum map without it, and after a
restart a cancelled child would keep its wave waiting.

The Ark gets one post when a hold starts and one when it ends, with the reason. The open
notice is kept in the state, so a restart repeats neither. The app has both as notices
(`needs-you.md`), kept before Discord is asked and with one id per hold, so a post that is
tried again until Discord took it stays one.

Every decision is a log line that starts with `Usage brake:`. A queue release starts
with `Brake queue:`.

## Why this is not the cap removed on 2026-10-27

- The old cap cut concurrency to 2, and to 1 from 90%, for **all** sessions, typed ones
  included, whenever the week was used faster than it passed. On 2026-10-19 a typed
  message waited over two hours behind 8 queued sessions. This one looks only at the
  absolute level, never at pace, and touches neither concurrency nor typed work.
- The reason for removing it was that holding back wastes five-hour capacity that does
  not carry over. This account has had no five-hour window since 2026-10-30, and the
  brake lifts 12 hours before the reset so the weekly capacity is not wasted either.

Record: `study/findings/`, "Unattended starts wait for the last part of the week".

## Known limits

- The line is on starts. Runs already going when it is reached go on, so usage can pass
  90% and does.
- An access token lasts a few hours and only a running session renews it. With nothing
  running for that long there is no reading, so the brake opens and The Ark says so. The
  first held start renews the token, and the brake can hold again from the next reading.
- An idle second account with an expired token can open the brake for a short time.
- A chain the owner approved can use the whole reserve.
