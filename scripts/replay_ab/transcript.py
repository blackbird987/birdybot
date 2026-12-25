"""Cut a session's transcript down to what was in its context at one moment.

``session_fork.fork_session`` cuts too, but it reads the whole file into
memory and writes the whole conversation back out, and the sessions a point
case comes from run to 100 MB and many compactions. This streams the file
twice: once to learn the shape, once to copy the rows it keeps.

What was in context at the cut is not only the ``parentUuid`` chain:

  * the chain stops at the last compaction, whose row has no parent;
  * that row names messages from before it that were kept word for word
    (``compactMetadata``), and those stand earlier in the file;
  * parallel tool calls leave rows beside the chain. One API message is
    written as a row per block, and each result hangs off its own call, so
    the chain passes through one of them and the others are siblings.

Leave any of these out and the first request of the replay is smaller than
the original's was. ``points.py check`` prints the original's context size at
the cut, and the first run shows the replay's, so the two can be compared.

The output is a private conversation. It goes to the cache folder, never into
the repo: a case file holds the session's id and the cut row, nothing else.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class _Row:
    parent: str | None
    line: int
    kind: str
    message: str | None = None                      # the API message id
    calls: list[str] = field(default_factory=list)      # tool_use ids it makes
    answers: list[str] = field(default_factory=list)    # tool_use ids it answers
    preserved: list[str] = field(default_factory=list)  # rows a compaction kept
    context: int = 0                                # tokens this reply was given


def _blocks(rec: dict) -> list[dict]:
    content = (rec.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _row(rec: dict, line: int) -> _Row:
    message = rec.get("message") or {}
    usage = message.get("usage") or {}
    meta = rec.get("compactMetadata") or {}
    kept = list((meta.get("preservedMessages") or {}).get("uuids") or [])
    segment = meta.get("preservedSegment") or {}
    return _Row(
        parent=rec.get("parentUuid"), line=line, kind=rec.get("type") or "",
        message=message.get("id") if rec.get("type") == "assistant" else None,
        calls=[b["id"] for b in _blocks(rec) if b.get("type") == "tool_use"],
        answers=[b["tool_use_id"] for b in _blocks(rec) if b.get("type") == "tool_result"],
        preserved=kept or [u for u in (segment.get("headUuid"), segment.get("tailUuid")) if u],
        context=sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                "cache_creation_input_tokens")),
    )


def _records(path: Path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            try:
                rec = json.loads(line)
            except ValueError:
                continue        # a live session's half-written last line
            if isinstance(rec, dict):
                yield i, rec


def _in_context(rows: dict[str, _Row], cut: str) -> set[str]:
    keep: set[str] = set()

    def chain(u: str | None) -> None:
        while u in rows and u not in keep:
            keep.add(u)
            for p in rows[u].preserved:
                if p in rows:
                    keep.add(p)
            u = rows[u].parent

    chain(cut)
    before = {u: r for u, r in rows.items() if r.line <= rows[cut].line}
    messages = {rows[u].message for u in keep} - {None}
    keep |= {u for u, r in before.items() if r.message in messages}
    calls = {c for u in keep for c in rows[u].calls}
    keep |= {u for u, r in before.items() if calls.intersection(r.answers)}
    return keep


def cut(source: Path, cut_uuid: str, dest: Path, session_id: str) -> dict:
    """Write the rows in context at ``cut_uuid`` to ``dest`` as ``session_id``.

    ``cut_uuid`` is a full row id or its first 8 characters. Returns the row
    count, the size of the last reply's context and what the cut row is.
    """
    rows: dict[str, _Row] = {}
    found = None
    for i, rec in _records(source):
        u = rec.get("uuid")
        if not isinstance(u, str) or rec.get("isSidechain"):
            continue
        rows[u] = _row(rec, i)
        if u.startswith(cut_uuid):
            found = u
            break               # nothing after the cut was in context
    if not found:
        raise RuntimeError(f"no row {cut_uuid} in {source.name}")
    keep = _in_context(rows, found)
    unanswered = ({c for u in keep for c in rows[u].calls}
                  - {a for u in keep for a in rows[u].answers})
    if unanswered:
        raise RuntimeError(f"cut {cut_uuid} leaves {len(unanswered)} tool call(s) without a "
                           "result: cut at the last result of that message")
    lines = {rows[u].line for u in keep}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as out:
        for i, rec in _records(source):
            if i > rows[found].line:
                break
            if i in lines:
                rec["sessionId"] = session_id
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
    replies = [rows[u] for u in keep if rows[u].context]
    return {"uuid": found, "rows": len(keep), "kind": rows[found].kind,
            "context": max(replies, key=lambda r: r.line).context if replies else 0}
