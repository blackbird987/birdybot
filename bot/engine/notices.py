"""What the bot has to tell the owner that is not about a session: the only reader
and writer of ``platform_state["discord"]["notices"]``, and the one function that
every such message goes through.

A key of its own next to ``forum_projects``, because an earlier version keeps that
whole and drops a top-level key it does not know (docs/design/way-back.md).

``tell`` keeps the notice first, with no await and before anybody asks whether
there is a lobby, and then does the send to Discord it was handed. So what Discord
refuses is still in the app. A notice that can't be kept is logged and the rest
goes on.

Two sorts. A STATE goes by itself when it stops being true. An EVENT goes with
"Got it", or after ``KEEP_SECS``. The table and the reasons are in
docs/design/needs-you.md.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from bot.platform.redact import redact_secrets

log = logging.getLogger(__name__)

PLATFORM = "discord"
KEY = "notices"

KEEP_SECS = 14 * 86_400
MAX_KEPT = 50
MAX_OVER = 100                # those that are over, to know a happening again
TEXT_CHARS = 400
NAME_CHARS = 80
FLAPS_SECS = 6 * 3600.0       # what comes and goes says so once in this time

Group = Literal["asks", "wrong", "news"]
STATE, EVENT = "state", "event"


@dataclass(frozen=True, slots=True)
class Kind:
    name: str
    group: Group                  # amber, red or neutral in the app
    sort: str
    title: str
    ping: str                     # fixed words: a locked phone shows them
    urgent: bool = False          # also during quiet hours


KINDS: tuple[Kind, ...] = (
    Kind("protection", "asks", STATE, "A protection of the PC is off",
         "Heavy work can slow down or stop the whole PC."),
    Kind("guest", "asks", EVENT, "A guest came in", "Somebody joined your server as a guest.", urgent=True),
    Kind("guest_open", "asks", EVENT, "A guest has no limits yet",
         "Somebody joined your server and could not be locked down.", urgent=True),
    Kind("code", "asks", EVENT, "A pairing code was made", "It lets one device into your app."),
    Kind("device", "asks", EVENT, "A new device can open your app", "If that was not you, forget it now.",
         urgent=True),
    Kind("login_not_held", "wrong", EVENT, "A new Claude login did not hold", "The old one came back. Sign in again."),
    Kind("schedule_failed", "wrong", EVENT, "A schedule failed", "Something you planned went wrong."),
    Kind("update_failed", "wrong", STATE, "The bot can't update itself", "It stays on the version it has."),
    Kind("restart_refused", "wrong", STATE, "No restart: the new version does not start",
         "The bot goes on with the version it has."),
    Kind("older_version", "wrong", STATE, "The bot runs an older version", "The new one does not start."),
    Kind("state_copy", "wrong", EVENT, "The bot started from a copy of its memory",
         "The last minutes before the restart can be missing."),
    Kind("monitor_down", "wrong", STATE, "A monitor gets no data", "It can't see what it watches."),
    Kind("monitor_level", "wrong", STATE, "A monitor sees a problem", "What it watches got worse."),
    Kind("not_delivered", "wrong", EVENT, "A report could not be delivered",
         "A session finished and its parent can't be reached."),
    Kind("hold_dropped", "wrong", EVENT, "A held message is gone", "Send it again from the app."),
    Kind("out_of_memory", "wrong", EVENT, "The bot was stopped for memory", "It started again by itself."),
    Kind("log_finding", "wrong", EVENT, "Something in the bot's log needs a look", "The check of the log found it."),
    Kind("key_seen", "wrong", EVENT, "A stored key ended up in a transcript", "Replace it if that matters."),
    Kind("test_message", "wrong", EVENT, "A test message came while tests are off",
         "Somebody has the address that tests use."),
    Kind("deploy_failed", "wrong", EVENT, "A deploy failed", "What runs may be the old version, or nothing."),
    Kind("fix_gave_up", "wrong", EVENT, "The bot could not fix it by itself", "Its tries are used up."),
    Kind("schedule_news", "news", EVENT, "A schedule found something new", "Something you planned has a result."),
    Kind("was_away", "news", EVENT, "The bot was away", "It is back."),
    Kind("updated", "news", EVENT, "The bot updated itself", "It restarts for that."),
    Kind("brake_on", "news", STATE, "The weekly brake is on", "Work that starts by itself waits."),
    Kind("brake_off", "news", EVENT, "The weekly brake is off again", "What waited starts again."),
    Kind("fix_held", "news", EVENT, "A repair was not started", "The weekly brake is on."),
    Kind("login_back", "news", EVENT, "A Claude login is back", "It came from your other machine."),
    Kind("prompt_review", "news", EVENT, "The prompt review proposes something", "It waits for your yes or no."),
)
BY_NAME = {k.name: k for k in KINDS}


@dataclass(frozen=True, slots=True)
class Notice:
    kind: Kind
    subject: str                  # with the kind it is what tells one from another
    text: str                     # what happened, plain and in one line
    since: float                  # what a ping goes by: it moves when it is news again
    last: float
    count: int = 1
    name: str = ""                # of the project or monitor, also on a locked phone
    repo: str | None = None
    thread_id: str | None = None  # where it belongs, when that is a session
    not_by: tuple[str, ...] = ()  # devices that can't clear it: it is about them

    @property
    def key(self) -> str:
        return f"notice:{self.kind.name}:{self.subject}"

    @property
    def stamp(self) -> str:
        """What a tap sends back, so that nothing goes that was not shown. A state
        is one and the same until it is worse. An event that happened again is not."""
        return f"{self.since:.3f}" if self.kind.sort == STATE else f"{self.since:.3f}:{self.count}"


def _num(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _raw(store: Any) -> dict[str, dict]:
    state = store.get_platform_state(PLATFORM)
    raw = state.get(KEY) if isinstance(state, dict) else None
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def _notice(raw: dict) -> Notice | None:
    """None for one that is over, and for what is not a notice of this version."""
    kind = BY_NAME.get(str(raw.get("kind")))
    if kind is None or raw.get("over") is not None or not (_num(raw.get("since")) and _num(raw.get("last"))):
        return None
    not_by = raw.get("not_by")
    return Notice(
        kind=kind, subject=str(raw.get("subject") or ""), text=str(raw.get("text") or ""),
        since=float(raw["since"]), last=float(raw["last"]),
        count=int(raw["count"]) if _num(raw.get("count")) else 1, name=str(raw.get("name") or ""),
        repo=str(raw["repo"]) if raw.get("repo") else None,
        thread_id=str(raw["thread_id"]) if raw.get("thread_id") else None,
        not_by=tuple(map(str, not_by)) if isinstance(not_by, list) else ())


def _standing(raw: dict, now: float) -> Notice | None:
    notice = _notice(raw)
    too_old = notice is not None and notice.kind.sort == EVENT and now - notice.last >= KEEP_SECS
    return None if too_old else notice


def read(store: Any, now: float | None = None) -> dict[str, Notice]:
    """Those that stand, by key, copied."""
    now = time.time() if now is None else now
    return {n.key: n for raw in _raw(store).values() if (n := _standing(raw, now))}


def _write(store: Any, kept: dict[str, dict], now: float) -> None:
    state = store.get_platform_state(PLATFORM)
    state[KEY] = _within_limits(kept, now)
    store.set_platform_state(PLATFORM, state)


def _within_limits(kept: dict[str, dict], now: float) -> dict[str, dict]:
    """At most ``MAX_KEPT`` that stand: the oldest events that ask nothing go first,
    then the oldest that do. A state never goes for its age."""
    def last(key: str) -> float:
        value = kept[key].get("over") or kept[key].get("last")
        return float(value) if _num(value) else 0.0

    stand, over = [], []
    for key, raw in kept.items():
        notice = _standing(raw, now)
        if notice is None:
            over.append(key)
        else:
            stand.append((notice.kind.group == "asks", notice.last, key, notice.kind.sort))
    events = sorted(s for s in stand if s[3] == EVENT)
    gone = {s[2] for s in events[:max(0, len(stand) - MAX_KEPT)]}
    gone |= {k for k in over if now - last(k) >= KEEP_SECS}
    gone |= set(sorted((k for k in over if k not in gone), key=last)[:-MAX_OVER])
    return {k: v for k, v in kept.items() if k not in gone}


def plain(text: str, limit: int = TEXT_CHARS) -> str:
    """One line without markup. Redacted before it is cut, or half a key stays."""
    said = " ".join(redact_secrets(str(text)).replace("**", "").replace("`", "").split())
    return said if len(said) <= limit else said[:limit - 3].rstrip() + "..."


def keep(store: Any, kind: str, subject: str, text: str, *, happening: str | None = None,
         level: int = 0, name: str = "", repo: str | None = None, thread_id: str | None = None,
         not_by: Iterable[str] = ()) -> None:
    """``happening``: the same one told again changes nothing, also when the owner
    said "Got it" in between. ``level``: it is news again once it is higher than it
    was. Never raises."""
    try:
        of, now = BY_NAME[kind], time.time()
        kept = _raw(store)
        key = f"notice:{kind}:{subject}"
        old = kept.get(key) or {}
        # It stopped being true by itself, so it is true again now.
        back = of.sort == STATE and old.get("over") is not None and not old.get("got_it")
        if happening is not None and old.get("happening") == happening and not back:
            return
        since, count = now, 1
        before = old["level"] if _num(old.get("level")) else 0
        if stood := _standing(old, now):
            since, count = now if level > before else stood.since, stood.count + 1
        elif back and level <= before and _num(old.get("since")) and now - old["since"] < FLAPS_SECS:
            since = old["since"]        # it comes and goes, and was told already
        if since != now:
            level = max(level, before)
        kept[key] = {
            "kind": kind, "subject": str(subject), "text": plain(text), "since": since, "last": now,
            "count": count, "name": plain(name, NAME_CHARS), "repo": repo or None,
            "thread_id": str(thread_id) if thread_id else None, "not_by": [str(d) for d in not_by],
            "happening": happening, "level": level}
        _write(store, kept, now)
    except Exception:
        log.exception("Could not keep a notice (%s)", kind)


async def tell(store: Any, kind: str, subject: str, text: str, *,
               send: Callable[[], Awaitable[Any]] | None = None, **more: Any) -> Any:
    """Keep it, then do the send to Discord as it always was: what that returns
    comes back, and what it raises is raised."""
    keep(store, kind, subject, text, **more)
    return await send() if send is not None else None


def clear(store: Any, kind: str, subject: str | None = None, *, but: Iterable[str] = ()) -> None:
    """It stopped being true, for one subject or for all of them ``but`` these.
    Writes nothing when there is nothing to clear. Never raises."""
    but = set(but)
    try:
        gone = {n.key for n in read(store).values()
                if n.kind.name == kind and n.subject not in but and subject in (None, n.subject)}
        _end(store, gone, got_it=False)
    except Exception:
        log.exception("Could not clear a notice (%s)", kind)


def got_it(store: Any, key: str) -> None:
    """The owner saw it. The same again is a new one."""
    _end(store, {key}, got_it=True)


def _end(store: Any, keys: set[str], *, got_it: bool) -> None:
    kept, now = _raw(store), time.time()
    ended = {k: {**kept[k], "over": now, "got_it": got_it, "text": ""} for k in keys if k in kept}
    if ended:
        _write(store, kept | ended, now)


def look_again(store: Any, *, started: bool = False) -> None:
    """What ended without anybody saying so: a schedule or monitor that is gone, or
    anything an older version or a stop skipped. At every start and every minute."""
    try:
        standing = {n.kind.name for n in read(store).values()}
        if not standing:
            return
        if "schedule_failed" in standing:
            from bot.engine import schedules
            for notice in read(store).values():
                # One that runs once is switched off after its run, and that is no answer.
                # Nor is a pause: it can be run again while it is paused.
                if notice.kind.name == "schedule_failed" and not (
                        (row := store.get_schedule(notice.subject))
                        and (row.enabled or not row.is_recurring or schedules.is_paused(store, row))):
                    clear(store, "schedule_failed", notice.subject)
        if standing & {"monitor_down", "monitor_level"}:
            monitors = store.get_platform_state(PLATFORM).get("monitors") or {}
            on = {str(name): m for name, m in monitors.items() if isinstance(m, dict) and m.get("enabled")}
            clear(store, "monitor_down", but=[n for n, m in on.items() if m.get("consecutive_failures")])
            clear(store, "monitor_level", but=[n for n, m in on.items()
                                               if m.get("last_attention_level", "ok") != "ok"])
        if "older_version" in standing:
            from bot import way_back
            if not way_back.running_old():
                clear(store, "older_version")
        if "brake_on" in standing:
            from bot.engine import usage_brake
            if not (usage_brake.announced(store) or usage_brake.holding_now(store).holding):
                clear(store, "brake_on")
        if started:
            clear(store, "restart_refused")     # a version started, so that is over
    except Exception:
        log.exception("Could not look at the notices again")
