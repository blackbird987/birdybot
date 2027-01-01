"""The weekly usage brake: near the weekly limit, new unattended starts wait.

The last ``reserve`` percent of the week (10 by default) stays for the owner.
While the brake holds, work nobody is waiting for (a schedule, a wake, a spawned
child, an automatic retry) stays where it is kept and starts later. A typed
message, a tap and a step of a chain that already runs are never held, and the
number of sessions that may run at once never changes.

Everything here fails open: no reading, an old reading or an exception means the
start goes ahead. ``docs/design/weekly-brake.md`` lists every start point and what
brings held work back.

State lives in platform_state under ``usage_brake``: ``reserve`` and ``off_until``
(set by ``/brake`` and in the own app), ``off_guess`` (the ``off_until`` that is not a
known reset) and ``notified`` (the start notice that is still open).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Literal, NamedTuple

from bot import config, replay_queue
from bot.engine import notices, plan_usage
from bot.platform.base import UNATTENDED_SOURCES, ButtonSpec
from bot.platform.recording import only_now
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

_STATE_KEY = "usage_brake"

# More than this would hold unattended work for most of the week, which is the
# cap that was removed on 2026-10-27, not a reserve.
MAX_RESERVE_PCT = 50

# How long one evaluation may answer for code that cannot await. The autonomy
# loop makes a new one every minute.
_EVALUATION_MAX_AGE_SECS = 180
# ``/brake off`` with no known weekly reset.
_OFF_DEFAULT = timedelta(days=7)

HOLDING = "holding"
DISABLED = "disabled"
OFF = "off"
RESERVE_ZERO = "reserve_zero"
NO_READING = "no_reading"
UNDER_LINE = "under_line"
LAST_HOURS = "last_hours"
RESET = "reset"


class Decision(NamedTuple):
    holding: bool
    reason: str
    # Of the account with the most left, which is the one that opens the brake.
    week_pct: float | None = None
    lifts_at: datetime | None = None
    resets_at: datetime | None = None

    @property
    def why_held(self) -> str:
        """For the log line of something this decision holds."""
        return f"weekly at {self.week_pct:.0f}%, lifts {self.lifts_at.isoformat()}"


_OPEN_UNKNOWN = Decision(False, NO_READING)


def _now() -> datetime:
    """The clock, one place for the harness to move it."""
    return datetime.now(timezone.utc)


# --- The rule --------------------------------------------------------------


def decide(readings: list, now: datetime, reserve: int, off_until: datetime | None) -> Decision:
    """Pure: hold only when every usable account has reached its reserve.

    A usable account that cannot be judged opens the brake. So does one inside
    the last hours before its weekly reset: what is left then would be lost.
    """
    if not config.USAGE_BRAKE_ENABLED:
        return Decision(False, DISABLED)
    if off_until is not None and now < off_until:
        return Decision(False, OFF)
    if reserve <= 0:
        return Decision(False, RESERVE_ZERO)

    spent: list[Decision] = []
    for r in readings or []:
        fresh = (
            r.week_pct is not None
            and now.timestamp() - r.fetched_at <= config.USAGE_BRAKE_MAX_READING_AGE_SECS
        )
        if r.state in (plan_usage.STATE_SIGNED_OUT, plan_usage.STATE_EXPIRED) and not fresh:
            continue  # nothing can start on it, so it has no say
        if r.week_pct is None:
            return _OPEN_UNKNOWN
        # A passed reset is a fact, however old the figure next to it is.
        if r.week_resets_at is not None and now >= r.week_resets_at:
            return Decision(False, RESET, 0.0)
        if not fresh or r.week_resets_at is None:
            return _OPEN_UNKNOWN
        if r.week_pct < 100 - reserve:
            return Decision(False, UNDER_LINE, r.week_pct, resets_at=r.week_resets_at)
        lifts_at = r.week_resets_at - timedelta(hours=config.USAGE_BRAKE_RELEASE_HOURS)
        if now >= lifts_at:
            return Decision(False, LAST_HOURS, r.week_pct, resets_at=r.week_resets_at)
        spent.append(Decision(True, HOLDING, r.week_pct, lifts_at, r.week_resets_at))
    if not spent:
        return _OPEN_UNKNOWN
    first = min(spent, key=lambda d: d.lifts_at)
    return first._replace(week_pct=min(d.week_pct for d in spent))


# --- State -----------------------------------------------------------------


def _state(store) -> dict:
    data = store.get_platform_state(_STATE_KEY)
    return data if isinstance(data, dict) else {}


def _save(store, **fields) -> None:
    """Merge *fields* into the state; None removes a key."""
    data = {**_state(store), **fields}
    store.set_platform_state(
        _STATE_KEY, {k: v for k, v in data.items() if v is not None}, persist=True)


def reserve_pct(store) -> int:
    """The reserve in use: what ``/brake N`` set, else config."""
    try:
        value = int(_state(store).get("reserve", config.USAGE_BRAKE_RESERVE_PCT))
    except (TypeError, ValueError):
        value = config.USAGE_BRAKE_RESERVE_PCT
    return max(0, min(MAX_RESERVE_PCT, value))


def off_until(store) -> datetime | None:
    """When ``/brake off`` ends, or None when it is not in force."""
    value = _state(store).get("off_until")
    if not isinstance(value, (int, float)):
        return None
    until = datetime.fromtimestamp(value, timezone.utc)
    return until if _now() < until else None


def off_is_a_guess(store) -> bool:
    """Is the end of the off only seven days on, because no reset was known?"""
    state = _state(store)
    # Compared and not just there: an older version sets a new end and leaves this one.
    return state.get("off_guess") is not None and state["off_guess"] == state.get("off_until")


def set_reserve(store, pct: int) -> int:
    pct = max(0, min(MAX_RESERVE_PCT, int(pct)))
    _save(store, reserve=pct, off_until=None)
    return pct


def switch_on(store) -> None:
    _save(store, off_until=None)


async def switch_off(store) -> datetime:
    """Off until the weekly reset, as it is read now."""
    try:
        readings = await plan_usage.get_plan_usage()
    except Exception:
        log.warning("Usage brake: no weekly reset to go by, off for seven days", exc_info=True)
        readings = []
    return switch_off_by(store, readings)


def switch_off_by(store, readings: list) -> datetime:
    """Off until the latest weekly reset in these readings, else seven days."""
    now = _now()
    resets = [r.week_resets_at for r in readings if r.week_resets_at and r.week_resets_at > now]
    until = max(resets, default=now + _OFF_DEFAULT)
    _save(store, off_until=until.timestamp(), off_guess=None if resets else until.timestamp())
    log.info("Usage brake: switched off until %s", until.isoformat())
    return until


# --- Asking ----------------------------------------------------------------

# The last readings, for code that cannot await. Readings and not the decision,
# so /brake off and a new reserve count at once.
_last_readings: tuple[datetime, list] | None = None
# What is known to be waiting, so a start asked about every few seconds logs one
# line when it is held and one when it goes.
_held: set[str] = set()


async def evaluate(store) -> Decision:
    """Read the usage and decide. Never raises: a failure is open."""
    global _last_readings
    if not config.USAGE_BRAKE_ENABLED:
        return Decision(False, DISABLED)
    try:
        readings = await plan_usage.get_plan_usage()
        _last_readings = (_now(), readings)
        return decide(readings, _now(), reserve_pct(store), off_until(store))
    except Exception:
        _last_readings = None
        log.warning("Usage brake: could not decide, holding nothing", exc_info=True)
        return _OPEN_UNKNOWN


def holding_now(store) -> Decision:
    """The last evaluation, for code that cannot await. Open once it is old."""
    try:
        if _last_readings is None:
            return _OPEN_UNKNOWN
        at, readings = _last_readings
        now = _now()
        if (now - at).total_seconds() > _EVALUATION_MAX_AGE_SECS:
            return _OPEN_UNKNOWN
        return decide(readings, now, reserve_pct(store), off_until(store))
    except Exception:
        log.warning("Usage brake: could not decide, holding nothing", exc_info=True)
        return _OPEN_UNKNOWN


async def may_start_unattended(store, what: str) -> bool:
    """May this unattended start go now? *what* names it in the log."""
    decision = await evaluate(store)
    if decision.holding:
        if what not in _held:
            _held.add(what)
            log.info("Usage brake: holding %s (%s)", what, decision.why_held)
        return False
    if what in _held:
        _held.discard(what)
        log.info("Usage brake: releasing %s (%s)", what, decision.reason)
    return True


async def skip_round(store, what: str) -> bool:
    """Skip this one, for work that is dropped while the brake holds, not kept."""
    decision = await evaluate(store)
    if decision.holding:
        log.info("Usage brake: skipped %s (%s)", what, decision.why_held)
    return decision.holding


def hold_entry(store, entry: dict, what: str) -> dict | None:
    """Put a start in the brake lane when the brake holds. None: start it now.

    Synchronous, from the last evaluation, so a caller that must not await can
    use it. One that can await calls ``evaluate`` first. An entry that cannot be
    saved starts, because a lost start is worse than an early one.
    """
    decision = holding_now(store)
    if not decision.holding:
        return None
    try:
        saved = replay_queue.append_brake_entry(entry)
    except Exception:
        log.exception("Usage brake: could not hold %s, starting it", what)
        return None
    log.info("Usage brake: holding %s in %s as %s (%s)",
             what, saved.get("channel_id"), saved["qid"], decision.why_held)
    return saved


async def post_hold_card(messenger, store, saved: dict, label: str) -> None:
    """The card of a held entry, with Run now and Cancel. Never raises."""
    d = holding_now(store)
    lifts = f" It lifts {_ts(d.lifts_at)}." if d.lifts_at else ""
    qid = saved["qid"]
    try:
        with only_now():
            message_id = await messenger.send_text(
                str(saved["channel_id"]),
                f"⏸ {label} is on hold: the weekly brake keeps the last "
                f"{reserve_pct(store)}% of the week for you. It starts by itself when "
                f"the brake lifts.{lifts}",
                buttons=[[ButtonSpec("Run now", f"usage_run:{qid}"),
                          ButtonSpec("Cancel", f"usage_cancel:{qid}")]],
                silent=True,
            )
        if message_id:
            replay_queue.set_message_id(qid, str(message_id))
    except Exception:
        log.warning("Usage brake: could not post the card of %s", qid, exc_info=True)


def is_unattended(ctx) -> bool:
    """Does nobody wait for the turn this request starts?

    The source says so, unless the owner tapped Run now on it while it waited.
    """
    return ctx.source in UNATTENDED_SOURCES and not ctx.owner_started


# --- The two notices -------------------------------------------------------


def _ts(when: datetime | None, style: str = "f") -> str:
    return f"<t:{int(when.timestamp())}:{style}>" if when else "an unknown time"


def start_notice(d: Decision, reserve: int) -> str:
    return (
        f"⏸ **Weekly brake on.** The week is at {d.week_pct:.0f}%, so the last {reserve}% "
        "is kept for you.\n"
        "New work nobody is waiting for now holds: schedules, wakes, spawned sessions, "
        "automatic retries and checks after a deploy. Your messages, your taps and chains "
        "that already run go on as normal.\n"
        f"It lifts {_ts(d.lifts_at)} ({_ts(d.lifts_at, 'R')}), or earlier when usage drops. "
        "`/brake` shows what waits, `/brake off` lets it all go."
    )


def end_notice(d: Decision, started: dict) -> str:
    pct = f"{d.week_pct:.0f}%" if d.week_pct is not None else "an unknown level"
    before = started.get("resets_at")
    # A reset pressed by hand gives a low figure and maybe a new date, not a
    # passed one.
    new_week = bool(
        d.reason == UNDER_LINE and d.resets_at and isinstance(before, (int, float))
        and d.resets_at.timestamp() - before > 3600
    )
    if d.reason == RESET or new_week:
        why = "the weekly limit was reset"
    else:
        why = {
            UNDER_LINE: f"weekly usage is back under the line, at {pct}",
            LAST_HOURS: f"the week resets {_ts(d.resets_at, 'R')}, so what is left may be used",
            OFF: "you switched it off",
            RESERVE_ZERO: "the reserve is set to 0",
            DISABLED: "it is disabled in the settings",
        }.get(d.reason, "weekly usage could not be read, and without a reading nothing is held")
    return f"▶ **Weekly brake off:** {why}. Held work now starts one at a time."


def announced(store) -> bool:
    """The owner was told that a hold started, and not yet that it ended."""
    return bool(_state(store).get("notified"))


async def tick(store, post: Callable[[str], Awaitable[bool]]) -> Decision:
    """Evaluate, and tell the owner once when a hold starts and once when it ends.

    The open notice is kept in the state, so a restart in between does not post
    either of them twice. *post* returns False when nothing was sent, and then
    the next tick tries again.
    """
    d = await evaluate(store)
    started = _state(store).get("notified")
    if d.holding and not started:
        reserve = reserve_pct(store)
        notices.clear(store, "brake_off")
        if await notices.tell(
                store, "brake_on", "week",
                f"The week is at {d.week_pct:.0f}%, so the last {reserve}% is kept for you. Work that "
                "starts by itself waits. Your messages, your taps and chains that run go on.",
                happening=f"after {_state(store).get('ended')}",
                send=lambda: post(start_notice(d, reserve))):
            _save(store, notified={
                "at": _now().timestamp(), "resets_at": d.resets_at.timestamp()})
            log.info("Usage brake: hold starts, weekly at %.0f%%, reserve %d%%, lifts %s",
                     d.week_pct, reserve, d.lifts_at.isoformat())
    elif not d.holding and started:
        said = end_notice(d, started if isinstance(started, dict) else {})
        notices.clear(store, "brake_on")
        if await notices.tell(store, "brake_off", "week", said.partition(":** ")[2],
                              happening=str(started), send=lambda: post(said)):
            _save(store, notified=None, ended=_now().timestamp())
            log.info("Usage brake: hold ends (%s)", d.reason)
    return d


# --- /brake ----------------------------------------------------------------


class Held(NamedTuple):
    """One kind of work that waits for the brake."""
    kind: Literal["starts", "schedules", "retries", "checks"]
    count: int
    channels: tuple[str, ...] = ()     # the threads it waits in
    repo: str = ""                     # of checks after a deploy


def waiting_now(store) -> list[Held]:
    """What is held right now, per kind of work, read where it is kept."""
    from bot.discord.fleet import _PENDING_KEY
    now = _now()

    def due(stamp: str | None) -> bool:
        when = parse_iso_utc(stamp)
        return when is not None and when <= now

    def places(ids) -> tuple[str, ...]:
        return tuple(dict.fromkeys(str(i) for i in ids if i))

    found = []
    queued = [e for e in replay_queue.read_queue() if replay_queue.waits_for_brake(e)]
    if queued:
        found.append(Held("starts", len(queued), places(e.get("channel_id") for e in queued)))
    schedules = [s for s in store.list_schedules() if due(s.next_run_at)]
    if schedules:
        found.append(Held("schedules", len(schedules), places(s.channel_id for s in schedules)))
    retries = [
        i for i in store.list_instances(all_=True)
        if i.unattended and i.cooldown_channel_id and due(i.cooldown_retry_at)
        and not store.chain_waiting_for(i.id)
    ]
    if retries:
        found.append(Held("retries", len(retries), places(i.cooldown_channel_id for i in retries)))
    for repo, entry in (store.get_platform_state("discord").get(_PENDING_KEY) or {}).items():
        if entry.get("held"):
            found.append(Held("checks", len(entry["entries"]), repo=repo))
    return found


def waiting_lines(store) -> list[str]:
    """The same for Discord, one line per kind of work."""
    def line(held: Held) -> str:
        n = held.count
        what = {
            "starts": f"{n} session start(s)", "schedules": f"{n} schedule(s) or wake(s)",
            "retries": f"{n} automatic {'retry' if n == 1 else 'retries'}",
            "checks": f"{n} post-deploy check(s) of {held.repo}",
        }[held.kind]
        shown = ", ".join(f"<#{i}>" for i in held.channels[:5]) + (", ..." if len(held.channels) > 5 else "")
        return f"{what}: {shown}" if shown else what

    return [line(held) for held in waiting_now(store)]


async def status_text(store) -> str:
    """What ``/brake`` answers."""
    d = await evaluate(store)
    waiting = waiting_lines(store)
    reserve = reserve_pct(store)
    until = off_until(store)
    if d.holding:
        head = f"⏸ **Holding** new unattended work. Lifts {_ts(d.lifts_at)} ({_ts(d.lifts_at, 'R')})."
    elif d.reason == OFF:
        head = f"**Switched off** until {_ts(until)}. `/brake on` turns it back on."
    elif d.reason == RESERVE_ZERO:
        head = "**Not holding:** the reserve is 0. `/brake 10` keeps the last 10% for you."
    elif d.reason == DISABLED:
        head = "**Not holding:** disabled in the settings (`USAGE_BRAKE_ENABLED`)."
    elif d.reason == LAST_HOURS:
        head = f"**Not holding:** the week resets {_ts(d.resets_at, 'R')}."
    elif d.reason == NO_READING:
        head = "**Not holding:** there is no usable weekly reading right now."
    else:
        head = "**Not holding:** weekly usage is under the line."
    lines = [head, f"Reserve: the last {reserve}% of the week (holds from {100 - reserve}%)."]
    readings = _last_readings[1] if _last_readings else []
    for r in readings:
        if r.week_pct is None:
            lines.append(f"- {r.label}: no weekly figure ({r.state.replace('_', ' ')})")
        else:
            age = max(0, int(_now().timestamp() - r.fetched_at) // 60) if r.stale else 0
            lines.append(
                f"- {r.label}: {r.week_pct:.0f}% used"
                + (f", resets {_ts(r.week_resets_at)}" if r.week_resets_at else "")
                + (f" (reading is {age} min old)" if age else ""))
    lines.append("**Waiting:** " + ("nothing." if not waiting else ""))
    lines += [f"- {w}" for w in waiting]
    return "\n".join(lines)


def _reset_for_tests() -> None:
    global _last_readings
    _last_readings = None
    _held.clear()
