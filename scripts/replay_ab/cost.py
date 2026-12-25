"""What a run cost, also when it never got to say so, and one ledger for it all.

The CLI reports cost only in the ``result`` event that closes a turn. A run
that was stopped once its behaviour was decided, that timed out or that
crashed has none, and used to count as 0. A cap fed zeros never stops
anything.

``charge`` prices such a run from the usage the stream does carry:

  * every assistant event repeats its message's usage, so each message id
    counts once, at the largest output seen for it;
  * the output figure in the stream is a running count taken early, so the
    visible characters set a floor, and thinking, which is not in it at all,
    comes from the CLI's own ``thinking_tokens`` events;
  * a compaction is a request of its own that no assistant event shows, only
    its ``compact_boundary``. One in the middle of a run reads its context
    from the cache; one that opens a run pays the input price for all of it;
  * a request may have been in flight when the run was stopped. It is charged
    as one more read of the last context;
  * 10% on top.

Checked on finished runs against the CLI's own figure (2026-12-25): with the
10% the estimate was 0.90 to 1.14 times the real cost, median 1.06, and for
the 42 with a compaction 1.06 to 1.20. Left out, the thinking events alone
made it 20 to 30% too low (one stream of an older CLI has none and stays too
low). A replay stopped right after an opening compaction of 164,699 tokens
cost 0.72 dollars; this says 0.88.

A run that carries no usable usage, or names a model that has no price here,
is charged its full per-run budget. So is an attempt the ledger has a start
for and no end: whoever started it died before it could be read.

``total_cost_usd`` of a resumed session includes what the original session
spent before the fork, so it is not this run's cost. ``own_cost`` adds up the
``model_usage_since_last_result`` figures instead, which are.
"""

from __future__ import annotations

import fcntl
import json
import secrets
import time
from pathlib import Path

# Dollars per million tokens: input, 5 minute cache write, 1 hour cache write,
# cache read, output. From platform.claude.com/docs/en/about-claude/pricing,
# read 2026-12-25. Look them up again before trusting an estimate later.
PRICES = {
    "claude-opus-5-6": (4, 5, 8, 0.20, 20),
    "claude-opus-5-5": (4, 5, 8, 0.20, 20),
    "claude-fable-5-2": (8, 10, 16, 0.20, 40),
    "claude-fable-5-1": (10, 12.5, 20, 0.25, 50),
    "claude-sonnet-5-6": (2, 2.5, 4, 0.10, 10),
    "claude-sonnet-5-5": (2, 2.5, 4, 0.10, 10),
}
HAIKU = "claude-haiku-5-5"
HAIKU_PRICES = ((0.10, 0.125, 0.20, 0.01, 0.50), (0.50, 0.625, 1, 0.05, 2.50))
HAIKU_STEP = 100_000   # prompts above this many tokens pay the second row
MARGIN = 1.10
FREE = {"cost": 0.0, "measured": 0.0, "estimated": 0.0, "kind": "measured"}   # never launched


def price(model: str | None, prompt_tokens: int) -> tuple | None:
    name = (model or "").split("[")[0]
    if name.startswith(HAIKU):
        return HAIKU_PRICES[prompt_tokens > HAIKU_STEP]
    return next((p for k, p in PRICES.items() if name.startswith(k)), None)


def read_events(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def _tokens(usage: dict) -> tuple[int, int, int, int]:
    made = usage.get("cache_creation") or {}
    five = made.get("ephemeral_5m_input_tokens") or 0
    hour = made.get("ephemeral_1h_input_tokens") or 0
    if not (five or hour):
        hour = usage.get("cache_creation_input_tokens") or 0
    return (usage.get("input_tokens") or 0, five, hour, usage.get("cache_read_input_tokens") or 0)


def estimate(events: list[dict], *, in_flight: bool = False) -> float | None:
    """Dollars for these events by the price list, or None when they cannot say."""
    msgs: dict[str, dict] = {}
    compactions = []   # (tokens before, tokens after, whether it opened the run)
    thinking = 0
    last = None
    for ev in events:
        if ev.get("type") == "system" and ev.get("subtype") == "thinking_tokens":
            thinking += ev.get("estimated_tokens_delta") or 0
        if ev.get("type") == "system" and ev.get("subtype") == "compact_boundary":
            meta = ev.get("compact_metadata") or {}
            compactions.append((meta.get("pre_tokens") or 0, meta.get("post_tokens") or 0, not msgs))
        if ev.get("type") != "assistant":
            continue
        m = ev.get("message") or {}
        usage = m.get("usage") or {}
        if not m.get("id") or not usage or m.get("model") == "<synthetic>":
            continue
        rec = msgs.setdefault(m["id"], {"model": m.get("model"), "tokens": (0, 0, 0, 0),
                                        "out": 0, "chars": 0})
        rec["tokens"] = max(rec["tokens"], _tokens(usage), key=sum)
        rec["out"] = max(rec["out"], usage.get("output_tokens") or 0)
        for b in m.get("content") or []:
            if isinstance(b, dict):
                rec["chars"] += len(b.get("text") or "")
                rec["chars"] += len(json.dumps(b["input"])) if "input" in b else 0
        last = rec
    if not msgs or not any(sum(r["tokens"]) for r in msgs.values()):
        return None
    total = 0.0
    for r in msgs.values():
        p = price(r["model"], sum(r["tokens"]))
        if p is None:
            return None
        total += sum(n * q for n, q in zip(r["tokens"], p)) + max(r["out"], r["chars"] / 3) * p[4]
    p = price(last["model"], sum(last["tokens"]))
    total += thinking * p[4]
    for before, after, opening in compactions:
        total += before * (p[0] if opening else p[3]) + after * p[4]
    if in_flight:
        total += sum(last["tokens"]) * p[3]
    return MARGIN * total / 1e6


def own_cost(results: list[dict]) -> float | None:
    """This run's own spend by the CLI's figures, without what a resume carried in."""
    if not results:
        return None
    if all("model_usage_since_last_result" in r for r in results):
        return sum(float(v.get("costUSD") or 0.0)
                   for r in results for v in (r["model_usage_since_last_result"] or {}).values())
    total = results[-1].get("total_cost_usd", results[-1].get("cost_usd"))
    return None if total is None else float(total)


def charge(path: Path, budget_usd: float) -> dict:
    """What one attempt counts for: {"cost", "measured", "estimated", "kind"}.

    ``kind`` is ``measured`` (the CLI said it all), ``estimated`` (some of it
    comes from the price list) or ``full`` (nothing usable, so the budget).
    """
    events = read_events(path)
    ends = [i for i, ev in enumerate(events) if ev.get("type") == "result"]
    measured = own_cost([events[i] for i in ends])
    after = events[ends[-1] + 1:] if ends else events
    if measured is not None and not any(ev.get("type") == "assistant" for ev in after):
        return {"cost": measured, "measured": measured, "estimated": 0.0, "kind": "measured"}
    guess = estimate(after, in_flight=True)
    if guess is None or (ends and measured is None):
        done = min(measured or 0.0, budget_usd)
        return {"cost": max(budget_usd, measured or 0.0), "measured": measured or 0.0,
                "estimated": budget_usd - done, "kind": "full"}
    return {"cost": (measured or 0.0) + guess, "measured": measured or 0.0,
            "estimated": guess, "kind": "estimated"}


class Ledger:
    """Append-only record of every attempt, shared by every invocation.

    An attempt is written down before it starts, with its budget, and closed
    with what it cost. ``total`` counts an open one at its full budget, so
    runs in flight reserve their room here, in this process or another, and
    an attempt nobody closed keeps counting. ``path=None`` keeps it in memory.
    """

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self._rows: list[dict] = []

    def rows(self) -> list[dict]:
        if self.path is None:
            return list(self._rows)
        return read_events(self.path)

    def _append(self, row: dict) -> None:
        if self.path is None:
            self._rows.append(row)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def start(self, label: str, budget_usd: float) -> str:
        rid = secrets.token_hex(6)
        self._append({"ev": "start", "id": rid, "t": round(time.time()), "label": label,
                      "budget": budget_usd})
        return rid

    def finish(self, rid: str, spent: dict) -> None:
        self._append({"ev": "end", "id": rid, "t": round(time.time()), **spent})

    def summary(self) -> dict:
        starts, ends = {}, {}
        for r in self.rows():
            (starts if r.get("ev") == "start" else ends)[r.get("id")] = r
        still_open = sum(r["budget"] for i, r in starts.items() if i not in ends)
        out = {"attempts": len(starts), "open": still_open, "measured": 0.0, "estimated": 0.0,
               "full": 0.0, "total": still_open}
        for r in ends.values():
            out["measured"] += r["measured"]
            out["full" if r["kind"] == "full" else "estimated"] += r["estimated"]
            out["total"] += r["cost"]
        return out

    def total(self) -> float:
        return self.summary()["total"]
