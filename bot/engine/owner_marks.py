"""What the owner decided about a session thread: closed, pinned, named.

The only reader and writer of two keys of ``platform_state["discord"]``:

    owner_marks  {thread_id: {"closed_at", "pinned_at", "name", "name_due"}}
    closings     {request_id: {"at", "due", "threads", "left", "stayed", "state"}}

They are keys of their own next to ``forum_projects``, and not a field on
``ThreadInfo``, because the bot can go back to an earlier version by itself
(docs/design/way-back.md). An earlier version drops a field and a top-level key
it does not know when it writes the state, and keeps these whole.

``closed_at`` is the moment the OWNER closed the session. The bot's own closes
never write it (docs/design/session-recap.md). Everything that was there by
then is dealt with, so nothing up to that moment asks for the owner any more,
and anything later does (docs/design/needs-you.md).
"""

from __future__ import annotations

from dataclasses import dataclass

PLATFORM = "discord"
KEY = "owner_marks"
CLOSINGS = "closings"


@dataclass(frozen=True, slots=True)
class Marks:
    closed_at: float | None = None
    pinned_at: float | None = None
    name: str | None = None
    name_due: float | None = None     # the name still has to go to Discord


NONE = Marks()


def _num(value) -> float | None:  # noqa: ANN001
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _marks(raw) -> Marks:  # noqa: ANN001
    if not isinstance(raw, dict):
        return NONE
    name = raw.get("name")
    return Marks(
        closed_at=_num(raw.get("closed_at")), pinned_at=_num(raw.get("pinned_at")),
        name=name if isinstance(name, str) and name.strip() else None,
        name_due=_num(raw.get("name_due")),
    )


def _raw(store, key: str = KEY) -> dict:  # noqa: ANN001
    state = store.get_platform_state(PLATFORM)
    raw = state.get(key) if isinstance(state, dict) else None
    return raw if isinstance(raw, dict) else {}


def read(store) -> dict[str, Marks]:  # noqa: ANN001
    """Every thread's marks, copied. A record that is not one is no mark."""
    return {str(tid): _marks(raw) for tid, raw in list(_raw(store).items())}


def of(store, thread_id: str | None) -> Marks:  # noqa: ANN001
    return _marks(_raw(store).get(str(thread_id))) if thread_id else NONE


def put(store, thread_id: str, *, persist: bool = True, **fields) -> None:  # noqa: ANN001
    """Set some marks of a thread, None taking one away. ``persist=False`` is for
    a caller that saves itself."""
    state = store.get_platform_state(PLATFORM)
    marks = dict(_raw(store))
    mine = dict(marks.get(str(thread_id)) or {}) | fields
    mine = {k: v for k, v in mine.items() if v is not None}
    if mine:
        marks[str(thread_id)] = mine
    else:
        marks.pop(str(thread_id), None)
    state[KEY] = marks
    store.set_platform_state(PLATFORM, state, persist=persist)


def forget(store, thread_id: str) -> None:  # noqa: ANN001
    """The thread is gone. Not saved here: whoever took it off the map does that."""
    state = store.get_platform_state(PLATFORM)
    marks = dict(_raw(store))
    if marks.pop(str(thread_id), None) is not None:
        state[KEY] = marks
        store.set_platform_state(PLATFORM, state, persist=False)


def is_closed(closed_at: float | None, *moments: float | None) -> bool:
    """Closed, and nothing of ``moments`` came after it. The one comparison the
    waiting list and the app's states both use."""
    return closed_at is not None and all(m is None or m <= closed_at for m in moments)


# --- closes that can still be undone (bot/discord/app_closing.py has the rules) ---

def closings(store) -> dict[str, dict]:  # noqa: ANN001
    """Copied, oldest first, without what is not a record of one."""
    return {str(k): dict(r) for k, r in _raw(store, CLOSINGS).items()
            if isinstance(r, dict) and _num(r.get("at")) is not None and _num(r.get("due")) is not None
            and isinstance(r.get("threads"), dict) and isinstance(r.get("left"), list) and r.get("state")}


def put_closing(store, request_id: str, record: dict | None, *, persist: bool = True) -> None:  # noqa: ANN001
    """None takes it away. ``persist=False`` is for a caller that saves itself."""
    state = store.get_platform_state(PLATFORM)
    known = {k: r for k, r in _raw(store, CLOSINGS).items() if k != request_id}
    if record is not None:
        known[request_id] = record
    state[CLOSINGS] = known
    store.set_platform_state(PLATFORM, state, persist=persist)
