"""Take a key that got in there out of the event log and the copy of the older conversations.

    python scripts/event_log_purge.py --secret NAME    # out of both, wherever this stored secret is
    python scripts/event_log_purge.py --event 1234     # one event of the log, by its id
    python scripts/event_log_purge.py --message 1234   # one message of the copy, by its id in Discord

    --yes    do not ask before removing

Only with the bot stopped (systemctl --user stop claude-bot.service). The log
is append-only for everything else, so this is run by hand and by nothing else.

There is no option that takes a value, on purpose: a key on a command line ends
up in the shell history and in the process list. Store it first (paste it in a
thread, or ``/secret add``) and name it here. No value is ever printed.

What it does: empties the text of each event, keeps its place in the thread
(id, time, kind, message id), removes the bot's copies of its pictures and files, notes the
removal as a ``removed`` event, rewrites the file so the old bytes are gone from
it, and then looks for the value in the raw files. It can be run again: an
interrupted run is finished by the next one.

The index of the search (``search.db``) goes first, all of it and whatever is
emptied, so nothing can be found by words that are on their way out. The bot makes
it again by itself, from what is left.

With a name it also looks inside the copies of files the bot sent, and an event
whose file holds the value is emptied like the others. A copy that no event names
any more goes too. A key that is only visible in a picture, or in a file that is
no text, is not found by name. Give the event's id for that one.

In the copy of the older conversations (``older.db``) a message keeps only its ids
and a mark, so it stays empty when that thread is copied again. The message in
Discord itself has to be deleted there by hand as well. The two files can't be
changed in one go: when the second fails after the first, this says so with exit 3,
and running it again finishes it.

Exit 0 done, 1 not confirmed, 2 refused (nothing changed), 3 something is left:
read the message. Limits, and what else may hold a copy: the "Purge" section of
docs/design/event-log.md. Harness: scripts/test_event_log.py, and for the older
conversations scripts/test_older_copy.py.
"""

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import contextlib
import html
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

_SCRIPT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPT_ROOT))

# Nothing that imports bot.config up here: it resolves DATA_DIR against the
# working directory and creates it. main() goes to the install root first.
from bot.procutil import (  # noqa: E402
    install_data_dir,
    install_root,
    is_bot_process,
    is_process_alive,
)

UNIT = "claude-bot.service"
DONE, DECLINED, REFUSED, LEFT_OVER = 0, 1, 2, 3

# What stays of an event's data: how things hang together, never what was said.
KEPT_KEYS = frozenset({
    "message_ids", "removed", "in_place", "delivered", "late", "unchanged", "error", "fallback",
    "silent", "state", "status", "shape", "origin", "prompt", "untrusted", "unattributed",
    "test_webhook", "stale", "text_unchanged", "dropped", "events", "count", "purged",
})
PICTURES = "pictures"  # the folders next to the log (config.PICTURES_DIR, config.FILES_DIR)
FILES = "files"
LISTED_IDS = 100    # ids named in the ``removed`` event; the count is always there
SHOWN = 50          # lines printed before the question
CHUNK = 1 << 20

CLOSING = """\
Also check, because this only cleaned what the bot keeps of the conversations:
- Delete the message in Discord by hand. This does not, and Discord still shows it.
- Revoke or replace the key anyway. The disk is btrfs, so old blocks and snapshots can outlive this.
- The index of the search is thrown away. The bot makes it again by itself, and until then the app says that older conversations may be missing in a search.
- The copy a phone keeps needs clearing too. A phone can hold a picture for a day, and a file it saved for good.
- A key in a picture, or in a file that is no text, is not found by its name. If it was in a screenshot, run this again with --event for that one, or with --message for an older conversation.
- Not touched: the bot's logs, its list of sessions with their names, saved results and session transcripts.
- Do this before /secret forget, and before storing a new value under the same name. After that only --event and --message can reach what is left.
- Keep the key stored until the older conversations are all copied (python scripts/older_copy.py state). Otherwise it may be copied in again."""
NO_MESSAGE = ("The copy of the older conversations has no message with that id. If it is not copied yet, delete it "
              "in Discord and it never gets in, or run older_copy.py first.")


class Refused(Exception):
    """Exit 2 with this message, nothing changed."""


# --- Finding ------------------------------------------------------------------


def _strings(value: object) -> Iterator[str]:
    """Every string in parsed JSON, keys included, and numbers as text."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif value is not None and not isinstance(value, bool):
        yield str(value)


def _parsed(data: str) -> dict | None:
    try:
        out = json.loads(data)
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def _holds(row: sqlite3.Row, holds: Callable[[str], bool]) -> bool:
    data = _parsed(row["data"])
    return (holds(row["body"]) or holds(row["data"])
            or (data is not None and any(map(holds, _strings(data)))))


def _reduced(data: str, holds: Callable[[str], bool]) -> str:
    kept = {k: v for k, v in (_parsed(data) or {}).items()
            if k in KEPT_KEYS and not any(map(holds, _strings(v)))}
    return json.dumps(kept | {"purged": True}, ensure_ascii=False)


def _is_purged(row: sqlite3.Row) -> bool:
    return not row["body"] and (_parsed(row["data"]) or {}).get("purged") is True


def _files_that_hold(folder: Path, value: str) -> frozenset[str]:
    """The ids of the copies of files with the value in them."""
    return frozenset(p.stem for p in (folder.iterdir() if folder.is_dir() else ())
            if not p.name.startswith(".") and p.is_file() and _file_holds(p, value))


def _matches(conn: sqlite3.Connection, holds: Callable[[str], bool],
             event: int | None, files: frozenset[str] = frozenset()) -> list[sqlite3.Row]:
    """The rows to empty, without their text. ``files``: copies that hold it."""
    if event is not None:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event,)).fetchone()
        if row is None:
            raise Refused("There is no event with that id.")
        found = [] if _is_purged(row) else [row["id"]]
    else:
        found = [r["id"] for r in conn.execute("SELECT id, body, data FROM events ORDER BY id")
                 if _holds(r, holds) or not files.isdisjoint(_copy_ids(r["id"], r["data"], "copies"))]
    return [conn.execute("SELECT id, ts, thread_id, kind FROM events WHERE id = ?", (i,)).fetchone()
            for i in found]


@dataclass(frozen=True)
class _Older:
    """What to empty in the copy of the older conversations."""
    messages: list[tuple[int, int]]     # thread and id
    titles: list[int]                   # threads

    def __bool__(self) -> bool:
        return bool(self.messages or self.titles)


def _older_matches(conn: sqlite3.Connection, holds: Callable[[str], bool], message: int | None) -> _Older:
    if message is not None:
        found = conn.execute("SELECT thread_id, id, purged FROM messages WHERE id = ?", (message,)).fetchall()
        if not found:
            raise Refused(NO_MESSAGE)
        return _Older([(r["thread_id"], r["id"]) for r in found if not r["purged"]], [])
    return _Older(
        [(r["thread_id"], r["id"]) for r in conn.execute("SELECT thread_id, id, body FROM messages")
         if holds(r["body"]) or any(map(holds, _strings(_parsed(r["body"]))))],
        [r["id"] for r in conn.execute("SELECT id, title, project FROM threads") if holds(r["title"]) or holds(r["project"])])


def _forms(value: str) -> list[str]:
    """The value as it is, as it looks inside JSON, and inside a page a session made."""
    return list({value, json.dumps(value, ensure_ascii=False)[1:-1], html.escape(value), html.escape(value, quote=False)})


def _matcher(forms: list[str]) -> Callable[[str], bool]:
    """Does a text hold one of these, by the rule the outbound filter uses?"""
    from bot.platform.redact import value_matcher

    matchers = [value_matcher(f) for f in forms]
    return lambda text: any(m(text) for m in matchers)


def _file_holds(path: Path, value: str) -> bool:
    # latin-1 maps every byte to one character, so the same rule works on bytes.
    raw = [f.encode("utf-8", "replace").decode("latin-1") for f in _forms(value)]
    holds = _matcher(raw)
    overlap = max(map(len, raw)) + 2
    with path.open("rb") as f:
        tail = ""
        while chunk := f.read(CHUNK):
            text = tail + chunk.decode("latin-1")
            if holds(text):
                return True
            tail = text[-overlap:]
    return False


def _found_in_files(db: Path, value: str) -> list[str]:
    """Names of the raw files that still hold the value."""
    from bot.store import search_store

    return [path.name for path in search_store.files(db)
            if path.exists() and _file_holds(path, value)]


# --- Changing -----------------------------------------------------------------


def _refuse_if_running(db: Path, root: Path) -> None:
    """A clear answer for the usual case. The lock is what really guards."""
    try:
        pid = int((db.parent / "bot.pid").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    if is_process_alive(pid) and is_bot_process(pid, root):
        raise Refused(
            f"The bot is running (pid {pid}). Stop it first: systemctl --user stop {UNIT}\n"
            "Killing the process is not enough, it is started again after 10 seconds.")


def _drop_index(file: Path) -> None:
    """Before anything is emptied: a stop halfway leaves no index that still knows the
    words. It can't be emptied row by row, because it does not notice a purge."""
    from bot.store import search_store

    try:
        search_store.remove(file)
    except OSError as e:
        raise Refused(f"The index of the search could not be removed ({type(e).__name__}). "
                      "No text was removed. Run this again.") from None


def _open_alone(db: Path, knows: int, what: str) -> sqlite3.Connection:
    """The database with the exclusive lock, held until the connection closes."""
    conn = sqlite3.connect(f"file:{quote(str(db))}?mode=rw", uri=True,
                           isolation_level=None, timeout=2)
    try:
        conn.row_factory = sqlite3.Row
        # Before the first read. Refused while anything else has the file open,
        # also when that does nothing.
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("COMMIT")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != knows:
            raise Refused(f"{what} has schema {version}, this script knows {knows}. Nothing was changed.")
    except sqlite3.Error as e:
        conn.close()
        raise Refused(f"{what}: could not get the file to itself ({e}). Is something else reading it? Nothing was changed.") from None
    except BaseException:
        conn.close()
        raise
    return conn


def _copy_ids(event: int, data: str, of: str) -> list[str]:
    """The ids of the bot's own copies, as the event names them, and the ones it
    has for a file that was fetched later. ``of``: ``pictures`` or ``copies``."""
    from bot.store.event_copies import fetched_id

    parsed = _parsed(data) or {}
    named, files = parsed.get(of), parsed.get("files")
    return ([str(p["id"]) for p in named if isinstance(p, dict) and "id" in p] if isinstance(named, list) else []) + [
        fetched_id(event, at) for at in range(len(files) if isinstance(files, list) else 0)]


def _empty_rows(conn: sqlite3.Connection, ids: list[int], holds: Callable[[str], bool],
                secret: str | None, data_dir: Path) -> int:
    """One transaction: all of it or none, the trigger included. The copies go
    before the event forgets their ids, so a file that stays stops all of it and
    the next run finds it again. How many went."""
    from bot.store import event_copies, event_log

    gone = 0
    note: dict = {"count": len(ids)}
    if len(ids) <= LISTED_IDS:
        note["events"] = ids
    if secret:
        note["secret"] = secret
    conn.execute("BEGIN EXCLUSIVE")
    try:
        conn.execute("DROP TRIGGER events_no_update")
        for i in ids:
            data = conn.execute("SELECT data FROM events WHERE id = ?", (i,)).fetchone()["data"]
            for folder, of in ((PICTURES, "pictures"), (FILES, "copies")):
                gone += event_copies.remove_of_event(data_dir / folder, i, _copy_ids(i, data, of))
            conn.execute("UPDATE events SET body = '', data = ? WHERE id = ?",
                         (_reduced(data, holds), i))
        conn.execute(event_log.NO_UPDATE_TRIGGER)
        conn.execute(event_log._INSERT, (time.time(), "", "removed", "system", "event_log_purge",
                                         None, None, "", json.dumps(note, ensure_ascii=False)))
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    return gone


def _empty_older(conn: sqlite3.Connection, found: _Older) -> None:
    """All of it or none. The rows stay, so copying again does not bring them back."""
    conn.execute("BEGIN EXCLUSIVE")
    try:
        conn.executemany("UPDATE messages SET body = '{}', purged = 1 WHERE thread_id = ? AND id = ?", found.messages)
        conn.executemany("UPDATE threads SET title = '', project = '' WHERE id = ?", [(id_,) for id_ in found.titles])
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise


def _rewrite_file(conn: sqlite3.Connection) -> None:
    """Leave no old page behind: not in the WAL, not in the free space."""
    for statement in ("PRAGMA wal_checkpoint(TRUNCATE)", "VACUUM", "PRAGMA wal_checkpoint(TRUNCATE)"):
        row = conn.execute(statement).fetchone()
        if row is not None and row[0]:
            raise sqlite3.OperationalError("the write-ahead file could not be emptied")


# --- The run ------------------------------------------------------------------


def _secret_value(name: str) -> str:
    """The stored value. A bad name is not repeated: it may be a pasted key."""
    from bot import vault

    try:
        value = vault.value_of(name)
    except vault.VaultUnavailable:
        raise Refused("The stored secrets cannot be read, so there is nothing to look for.") from None
    if value is None:
        raise Refused("No stored secret has that name. /secret list shows them. "
                      "Give the name here, never the key itself.")
    if len(value) < vault.LITERAL_MIN_LEN:
        raise Refused(f"That value is under {vault.LITERAL_MIN_LEN} characters, too short to look "
                      "for: it would match ordinary text. Use --event or --message.")
    return value


def _confirmed(ask: Callable[[str], str]) -> bool:
    try:
        return ask("Remove the text of these for good? Type yes: ").strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _show(what: str, lines: list[str]) -> None:
    print(f"{len(lines)} {what} to empty")
    for line in lines[:SHOWN]:
        print(f"  {line}")
    if len(lines) > SHOWN:
        print(f"  and {len(lines) - SHOWN} more")


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _not_copied(data: Path, threads: dict) -> str:
    """A key that nobody knows any more is not recognised when they are copied."""
    import older_copy

    try:
        found = older_copy.count(threads, older_copy.known(older_copy.read_state(data), data))
    except (older_copy.Refused, older_copy.Stopped):
        return "How many older conversations are not copied yet could not be told. Keep the key stored until they all are."
    left = found["not done"] + found["failed"]
    return f"{left} older conversation(s) are not copied yet. Keep the key stored until they are, or it can get in then." if left else ""


def _purge(db: Path, root: Path, secret: str | None, event: int | None, message: int | None, yes: bool,
           ask: Callable[[str], str]) -> int:
    from bot import config
    from bot.app_server.model import created_at
    from bot.store import event_log, older_store

    index = db.with_name(config.SEARCH_FILE.name)
    older = db.with_name(older_store.path().name)
    if message is None and not db.exists():
        raise Refused(f"There is no event log at {db}.")
    if message is not None and not older.exists():
        raise Refused(NO_MESSAGE)
    _refuse_if_running(db, root)
    value = _secret_value(secret) if secret is not None else None
    holds = _matcher(_forms(value)) if value is not None else lambda _text: False

    with contextlib.ExitStack() as held:
        # Everything that can refuse comes first, for both files.
        log = old = None
        if event is None:
            try:
                held.enter_context(older_store.only_one(db.with_name(older_store.lock_path().name)))
            except older_store.InUse:
                raise Refused("The older conversations are being copied. Stop that first, or wait until it is done. "
                              "Nothing was changed.") from None
        if message is None:
            log = held.enter_context(contextlib.closing(_open_alone(db, event_log.SCHEMA_VERSION, "The log")))
        if event is None and older.exists():
            old = held.enter_context(contextlib.closing(
                _open_alone(older, older_store.SCHEMA_VERSION, "The copy of the older conversations")))
        rows, said = [], _Older([], [])
        try:
            if log is not None:
                files = _files_that_hold(db.parent / FILES, value) if value is not None else frozenset()
                rows = _matches(log, holds, event, files)
            if old is not None:
                said = _older_matches(old, holds, message)
        except sqlite3.Error as e:
            raise Refused(f"One of the files can't be read ({e}). Nothing was changed.") from None
        except OSError as e:
            raise Refused(f"A picture or file could not be read ({type(e).__name__}). "
                          "No text was removed. Run this again.") from None
        if log is not None:
            _show("event(s)", [f"#{r['id']}  {_when(r['ts'])}  {r['kind']}  thread {r['thread_id'] or '-'}" for r in rows])
        if old is not None:
            _show("message(s) of older conversations",
                  [f"{id_}  {_when(created_at(str(id_)))}  thread {thread}" for thread, id_ in said.messages])
            if said.titles:
                _show("title(s) of older conversations", [f"thread {id_}" for id_ in said.titles])
        elif event is None:
            print("There is no copy of the older conversations.")
        if (rows or said) and not yes and not _confirmed(ask):
            print("Nothing was changed.")
            return DECLINED

        _drop_index(index)
        if log is not None:
            try:
                log.execute("PRAGMA secure_delete = ON")
                if rows and (gone := _empty_rows(log, [r["id"] for r in rows], holds, secret, db.parent)):
                    print(f"{gone} picture(s) or file(s) removed")
            except sqlite3.Error as e:
                raise Refused(f"The log could not be changed ({e}). No text was removed.") from None
            except OSError as e:
                raise Refused(f"A picture or file could not be removed ({type(e).__name__}). "
                              "No text was removed. Run this again.") from None
        if old is not None:
            try:
                old.execute("PRAGMA secure_delete = ON")
                if said:
                    _empty_older(old, said)
            except sqlite3.Error as e:
                if not rows:
                    raise Refused(f"The copy of the older conversations could not be changed ({e}). "
                                  "No text was removed.") from None
                print(f"NOT clean: the events are emptied, but the copy of the older conversations is not ({e}). "
                      "Run this again.", file=sys.stderr)
                return LEFT_OVER
        left = 0
        try:
            # With nothing to empty as well: that finishes an interrupted run.
            if log is not None:
                _rewrite_file(log)
                left += len(_matches(log, holds, event))
            if old is not None:
                _rewrite_file(old)
                again = _older_matches(old, holds, message)
                left += len(again.messages) + len(again.titles)
        except sqlite3.Error as e:
            print(f"The text is emptied, but a file still holds old copies ({e}). "
                  "Run this again.", file=sys.stderr)
            return LEFT_OVER
        threads = older_store.read_threads(old) if old is not None else {}
    if value is not None and (alone := _files_that_hold(db.parent / FILES, value)):
        # Its event was emptied before, or was never written.
        for path in (db.parent / FILES).iterdir():
            if path.stem in alone:
                with contextlib.suppress(OSError):
                    path.unlink()
        stayed = len(_files_that_hold(db.parent / FILES, value))
        left += stayed
        print("A copy of a file could not be removed." if stayed else
              f"{len(alone)} file(s) that belong to no event removed")
    # Only now: opening and closing the file by hand drops SQLite's lock on it.
    files = _found_in_files(db, value) + _found_in_files(older, value) + _found_in_files(index, value) if value is not None else []
    if left or files:
        where = ", ".join(files) or "the events or the older conversations"
        print(f"NOT clean: something is still in {where}. The key may be split over two "
              "pages or events, or sit in a field this does not empty.", file=sys.stderr)
        return LEFT_OVER
    print("Done. " + ("The text is gone" if value is None else "The text is gone, and the raw files no longer hold the value") + ".")
    if value is not None and (more := _not_copied(db.parent, threads)):
        print(more)
    print(CLOSING)
    return DONE


def run(db: Path, root: Path, *, secret: str | None = None, event: int | None = None,
        message: int | None = None, yes: bool = False, ask: Callable[[str], str] = input) -> int:
    """Purge the log at ``db``, and the copy of the older conversations next to it. ``root`` is the install the bot would run from."""
    try:
        return _purge(db, root, secret, event, message, yes, ask)
    except Refused as e:
        print(e, file=sys.stderr)
        return REFUSED


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        """argparse quotes what it did not understand, and that may be a key."""
        self.print_usage(sys.stderr)
        self.exit(REFUSED, "Give one of --secret NAME, --event ID or --message ID (a number), and nothing else.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        description="Take the text of events and older messages out of what the bot keeps. Only with the bot stopped.",
        epilog="No option takes a secret's value: store it first and give its name.",
        allow_abbrev=False)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--secret", metavar="NAME", help="the name of a stored secret, never its value")
    which.add_argument("--event", metavar="ID", type=int, help="the id of one event")
    which.add_argument("--message", metavar="ID", type=int, help="the id in Discord of one message of an older conversation")
    parser.add_argument("--yes", action="store_true", help="do not ask before removing")
    args = parser.parse_args(argv)

    root = install_root(_SCRIPT_ROOT)
    db = install_data_dir(root) / "events.db"
    os.chdir(root)
    return run(db, root, secret=args.secret, event=args.event, message=args.message, yes=args.yes)


if __name__ == "__main__":
    sys.exit(main())
