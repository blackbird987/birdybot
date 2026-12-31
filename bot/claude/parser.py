"""Parse Claude CLI stream-json output."""

from __future__ import annotations

import json
import os
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from .models import context_tokens_from_usage
from .types import RunResult

log = logging.getLogger(__name__)


@dataclass
class ProgressEvent:
    """A progress update extracted from stream-json."""
    turn: int = 0
    tool_name: str | None = None
    message: str = ""
    detail: str = ""  # Verbose info (tool input snippet)


def parse_stream_line(line: str) -> dict | None:
    """Parse a single line of stream-json output. Returns dict or None."""
    line = line.strip()
    if not line:
        return None
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        log.debug("Non-JSON line from Claude CLI: %s", line[:200])
        return None


def _content_blocks(event: dict, block_type: str):
    """Yield the blocks of one type in a message event."""
    content = event.get("content", [])
    if not content:
        msg = event.get("message", {})
        if isinstance(msg, dict):
            content = msg.get("content", [])
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == block_type:
            yield block


def iter_tool_blocks(event: dict):
    """Yield (tool_name, tool_input) for each tool_use block in an event."""
    etype = event.get("type", "")
    if etype == "assistant":
        for block in _content_blocks(event, "tool_use"):
            yield block.get("name", ""), block.get("input", {})
    elif etype == "content_block_start":
        cb = event.get("content_block", {})
        if cb.get("type") == "tool_use":
            yield cb.get("name", ""), cb.get("input", {})


def _norm_path(p):
    return p.replace('\\', '/').rstrip('/')


def _path_under(candidate, parent):
    if not candidate or not parent:
        return False
    c = _norm_path(candidate)
    p = _norm_path(parent)
    if os.name == 'nt':
        c = c.lower()
        p = p.lower()
    return c == p or c.startswith(p + '/')


def detect_path_poisoning(event, worktree_path, repo_path):
    if not worktree_path or not repo_path:
        return []
    hits = []
    for tool_name, tool_input in iter_tool_blocks(event):
        if not isinstance(tool_input, dict):
            continue
        if tool_name in ('Edit', 'Write', 'MultiEdit'):
            fp = tool_input.get('file_path')
        elif tool_name == 'NotebookEdit':
            fp = tool_input.get('notebook_path')
        else:
            continue
        if not isinstance(fp, str) or not fp:
            continue
        if _path_under(fp, worktree_path):
            continue
        if _path_under(fp, repo_path):
            hits.append(fp)
    return hits


def extract_progress(event: dict) -> ProgressEvent | None:
    """Extract a user-friendly progress event from a stream-json message."""
    etype = event.get("type", "")

    # Assistant turn with tool use
    if etype == "assistant":
        message = event.get("message", {})
        turn = message.get("turn", 0) if isinstance(message, dict) else 0
        # Look for tool_use in content blocks
        content = event.get("content", [])
        if not content and isinstance(message, dict):
            content = message.get("content", [])
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tool = block.get("name", "thinking")
                tool_input = block.get("input", {})
                detail = _tool_detail(tool, tool_input)
                return ProgressEvent(
                    turn=turn, tool_name=tool,
                    message=f"Turn {turn} — {_friendly_tool(tool)}",
                    detail=f"Turn {turn} — {detail}" if detail else "",
                )
        if turn:
            return ProgressEvent(turn=turn, message=f"Turn {turn} — thinking...")
        return None

    # Content block delta with tool info
    if etype == "content_block_start":
        cb = event.get("content_block", {})
        if cb.get("type") == "tool_use":
            tool = cb.get("name", "")
            tool_input = cb.get("input", {})
            detail = _tool_detail(tool, tool_input)
            return ProgressEvent(
                tool_name=tool,
                message=f"Using {_friendly_tool(tool)}...",
                detail=f"{detail}..." if detail else "",
            )

    # System message about turn
    if etype == "system" and "turn" in str(event):
        return ProgressEvent(message="Processing...")

    return None


def extract_usage(event: dict) -> dict | None:
    """Return the ``message.usage`` dict from an assistant event (with model).

    Returns None when the event is not an assistant turn or when usage is
    missing/malformed.  The ``model`` name is folded into the returned dict
    so downstream code can resolve the context-window size.
    """
    if not isinstance(event, dict) or event.get("type") != "assistant":
        return None
    msg = event.get("message")
    if not isinstance(msg, dict):
        return None
    usage = msg.get("usage")
    if not isinstance(usage, dict):
        return None
    out = dict(usage)
    model = msg.get("model")
    if model:
        out["model"] = model
    return out


def _is_subagent_event(event: dict) -> bool:
    """True for an event a Task sub-agent wrote rather than the main agent.

    Transcripts mark these ``isSidechain``, the live stream names the tool call
    that spawned them in ``parent_tool_use_id``.
    """
    return event.get("isSidechain") is True or bool(event.get("parent_tool_use_id"))


def open_background_tasks(event: dict) -> list[str] | None:
    """What a ``background_tasks_changed`` event says is still running.

    None for any other event, so an empty list always means "the last one just
    ended".
    """
    if event.get("type") != "system" or event.get("subtype") != "background_tasks_changed":
        return None
    tasks = event.get("tasks")
    return [
        t.get("description") or "background job"
        for t in (tasks if isinstance(tasks, list) else [])
        if isinstance(t, dict)
    ]


class BackgroundJobs:
    """Which tool call each background task belongs to, read from the stream.

    ``background_tasks_changed`` says what is open but not whose it is, and it
    comes just before the ``task_started`` that does, so the two are joined when
    asked and not when a task starts.
    """

    def __init__(self) -> None:
        self._open: set[str] = set()
        self._call_of: dict[str, str] = {}
        self._timeout_of: dict[str, float] = {}

    def longest_timeout(self) -> float:
        """The longest ``timeout`` in seconds that an open job's call named, or 0."""
        return max((self._timeout_of.get(self._call_of.get(t, ""), 0.0) for t in self._open),
                   default=0.0)

    def note(self, event: dict) -> list[str]:
        """Take one event. Returns the ids of the tool calls that just ended.

        A call that came back as an error without starting a task counts as
        ended too: a hook refused it, so no task event will ever name it.
        """
        kind = event.get("type")
        if kind == "assistant":
            for block in _content_blocks(event, "tool_use"):
                args = block.get("input")
                if isinstance(args, dict) and args.get("run_in_background") is True:
                    ms = args.get("timeout")
                    if isinstance(ms, (int, float)) and isinstance(block.get("id"), str):
                        self._timeout_of[block["id"]] = ms / 1000
            return []
        if kind == "user":
            started = set(self._call_of.values())
            return [
                call for block in _content_blocks(event, "tool_result")
                if block.get("is_error")
                and isinstance(call := block.get("tool_use_id"), str)
                and call not in started
            ]
        if kind != "system":
            return []
        if event.get("subtype") == "task_started":
            task, call = event.get("task_id"), event.get("tool_use_id")
            if isinstance(task, str) and isinstance(call, str):
                self._call_of[task] = call
        elif event.get("subtype") == "background_tasks_changed":
            tasks = event.get("tasks")
            now_open = {
                t["task_id"] for t in (tasks if isinstance(tasks, list) else [])
                if isinstance(t, dict) and isinstance(t.get("task_id"), str)
            }
            ended, self._open = self._open - now_open, now_open
            return [self._call_of[t] for t in sorted(ended) if t in self._call_of]
        return []


def last_assistant_text(events: list[dict]) -> str:
    """Return concatenated text of the most recent main-agent assistant message.

    Skips sub-agent events, which would otherwise mask the main agent's last
    text.
    """
    for event in reversed(events):
        if event.get("type") != "assistant":
            continue
        if _is_subagent_event(event):
            continue
        msg = event.get("message") or event
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        parts = [
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        if parts:
            return "\n".join(parts).strip()
    return ""


def format_ask_question(tool_input: dict) -> str:
    """Render an AskUserQuestion tool input into readable text.

    The tool schema carries a ``questions`` array — each item has
    ``question``, ``header``, ``options`` (``label``/``description``) and
    ``multiSelect``.  The questions and their options live in the tool call,
    NOT in the assistant's text, so without rendering them here the user only
    ever sees Claude's preamble and never the actual choices.

    Falls back to a legacy singular ``question`` string if that's all present.
    """
    if not isinstance(tool_input, dict):
        return ""
    questions = tool_input.get("questions")
    if not isinstance(questions, list):
        legacy = tool_input.get("question", "")
        return legacy if isinstance(legacy, str) else ""
    blocks: list[str] = []
    for q in questions:
        if not isinstance(q, dict):
            continue
        lines: list[str] = []
        text = q.get("question", "")
        if text:
            lines.append(f"**{text}**")
        opts = q.get("options")
        if isinstance(opts, list):
            for opt in opts:
                if not isinstance(opt, dict):
                    continue
                label = opt.get("label", "")
                desc = opt.get("description", "")
                if not label:
                    continue
                lines.append(f"• **{label}** — {desc}" if desc else f"• {label}")
        if lines:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks).strip()


def _record_tool_use(result: RunResult, block: dict, tools_seen: set[str]) -> None:
    """Note one ``tool_use`` block: last tool, first-seen order, Bash commands."""
    name = block.get("name", "")
    if name:
        result.last_tool = name
    if name and name not in tools_seen:
        tools_seen.add(name)
        result.tools_used.append(name)
    if name == "Bash":
        cmd = block.get("input", {}).get("command", "")
        if cmd:
            result.bash_commands.append(cmd[:200])


def _result_text_from(result_data: object) -> str | None:
    """The final text a ``result`` event carries, in any of its three shapes."""
    if isinstance(result_data, str):
        return result_data
    if isinstance(result_data, list):
        parts = []
        for block in result_data:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "\n".join(parts)
    if isinstance(result_data, dict):
        return result_data.get("text", str(result_data))
    return None


# An earlier turn this long reads as an answer. Progress notes between tool calls
# stay well under it: the longest in the seven saved reports built from them was
# 344 characters.
_EARLIER_ANSWER_MIN_CHARS = 500
# The final message is only a sign-off next to the answer below this share of
# its length.
_SIGN_OFF_MAX_SHARE = 0.15


def _turn_text(turn: list[str]) -> str:
    return "\n".join(t for t in turn if t.strip())


def _with_earlier_answer(result_text: str, assistant_turns: list[list[str]]) -> str:
    """Keep an earlier answer when the final message only signs off after it.

    The CLI's ``result`` carries only the last message, so "Committed." after a
    long report would lose the report. Only the most recent long turn is kept:
    gluing every earlier turn on turned the progress notes of a session into its
    final message.
    """
    if not result_text:
        return result_text
    for turn in reversed(assistant_turns[:-1]):
        text = _turn_text(turn)
        if len(text) >= _EARLIER_ANSWER_MIN_CHARS:
            if len(result_text) < len(text) * _SIGN_OFF_MAX_SHARE:
                return text + "\n\n" + result_text
            break
    return result_text


def _apply_result_event(
    result: RunResult, result_event: dict, assistant_turns: list[list[str]],
) -> None:
    """Copy the ``result`` event's totals, text and error onto ``result``."""
    result.session_id = result_event.get("session_id")
    # The CLI names it total_cost_usd. Reading only the older cost_usd left
    # every run recorded at $0 and every dollar gate inert.
    cost = result_event.get("total_cost_usd")
    if cost is None:
        cost = result_event.get("cost_usd")
    result.cost_usd = float(cost or 0.0)
    result.duration_ms = result_event.get("duration_ms", 0)
    result.duration_api_ms = result_event.get("duration_api_ms", 0)
    result.is_error = result_event.get("is_error", False)
    result.num_turns = result_event.get("num_turns", 0)
    # Tokens may be top-level or nested under "usage"
    usage = result_event.get("usage") or {}
    result.input_tokens = (
        result_event.get("input_tokens")
        or usage.get("input_tokens")
        or 0
    )
    result.output_tokens = (
        result_event.get("output_tokens")
        or usage.get("output_tokens")
        or 0
    )

    text = _result_text_from(result_event.get("result", ""))
    if text is not None:
        result.result_text = text
    result.result_text = _with_earlier_answer(result.result_text, assistant_turns)

    if result.is_error and not result.result_text:
        errors_list = result_event.get("errors", [])
        if errors_list:
            result.error_message = "; ".join(str(e) for e in errors_list)
        else:
            result.error_message = result_event.get("error", "Unknown error")


def _fallback_turn_text(assistant_turns: list[list[str]]) -> str:
    """Text for a run with no result event.

    Prefers the last substantial turn over joining everything, which avoids
    a wall of text built from narration turns.
    """
    for turn in reversed(assistant_turns):
        text = _turn_text(turn)
        if len(text) >= 100:
            return text
    return "\n".join(t for turn in assistant_turns for t in turn if t.strip())


def extract_result(events: list[dict]) -> RunResult:
    """Extract the final result from accumulated stream-json events.

    Tracks the main agent's text per assistant turn.  The CLI ``result`` event
    only carries the *last* turn's text, so an earlier answer is kept when that
    text is only a sign-off after it (``_with_earlier_answer``).

    A run that waited on a background job has one ``result`` per time the model
    stopped. The last one wins: its cost and API time are already cumulative, but
    each counts only its own turns and working time, so those are added up. The
    wait itself is in neither.
    """
    result = RunResult()

    # Single-pass: collect tools, per-turn text, and the result event
    tools_seen: set[str] = set()
    result_events: list[dict] = []
    latest_usage: dict | None = None
    # Session-total cache accounting — each assistant event reports per-call
    # usage, so summing gives the true session total. Without this, only the
    # final call's numbers would be persisted, masking real cache efficiency.
    total_cache_read = 0
    total_cache_creation = 0
    # Per-turn text tracking: each assistant event starts a new turn
    assistant_turns: list[list[str]] = []
    current_turn: list[str] = []

    for event in events:
        etype = event.get("type", "")

        if etype == "assistant":
            # Each assistant event = new turn — save previous if it had text
            if current_turn:
                assistant_turns.append(current_turn)
            current_turn = []
            usage = extract_usage(event)
            if usage:
                latest_usage = usage
                total_cache_read += int(usage.get("cache_read_input_tokens") or 0)
                total_cache_creation += int(usage.get("cache_creation_input_tokens") or 0)

            content = event.get("content", [])
            if not content:
                message = event.get("message", {})
                if isinstance(message, dict):
                    content = message.get("content", [])
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict):
                    if block.get("type") == "tool_use":
                        _record_tool_use(result, block, tools_seen)
                    elif block.get("type") == "text" and not _is_subagent_event(event):
                        current_turn.append(block.get("text", ""))
        # content_block_start: tool/bash tracking only — no turn text
        elif etype == "content_block_start":
            cb = event.get("content_block", {})
            if cb.get("type") == "tool_use":
                _record_tool_use(result, cb, tools_seen)
        elif etype == "result":
            result_events.append(event)

    # Save final turn
    if current_turn:
        assistant_turns.append(current_turn)

    # cache_*_tokens are session totals (sum across every assistant call).
    # context_tokens stays a snapshot of the final call — it represents the
    # context-window size at end of session, not a cumulative figure.
    if latest_usage:
        result.cache_read_tokens = total_cache_read
        result.cache_creation_tokens = total_cache_creation
        result.context_tokens = context_tokens_from_usage(latest_usage)
        model = latest_usage.get("model")
        if isinstance(model, str):
            result.model = model

    if result_events:
        _apply_result_event(result, result_events[-1], assistant_turns)
        result.num_turns = sum(ev.get("num_turns") or 0 for ev in result_events)
        result.duration_ms = sum(ev.get("duration_ms") or 0 for ev in result_events)

    if not result.result_text and assistant_turns:
        result.result_text = _fallback_turn_text(assistant_turns)

    return result


def extract_summary(text: str, max_len: int = 500) -> str:
    """Extract first paragraph as summary, max max_len chars."""
    if not text:
        return ""

    # The summary is display copy (result card, /list, parent notices), so the
    # engine control marker must not survive into it: a held-back nudge whose
    # whole reply is [TURN_COMPLETE] otherwise shows exactly that on its card.
    # Imported here because bot.platform.formatting imports bot.claude.types.
    # A directive at the end of a short answer is no part of what it says either.
    from bot.platform.formatting import collapse_bot_directives, strip_verify_blocks
    text = collapse_bot_directives(strip_verify_blocks(text))

    # Strip leading whitespace and markdown headers
    text = text.strip()
    text = re.sub(r'^#+\s+', '', text)

    # First paragraph: split on double newline
    paragraphs = re.split(r'\n\s*\n', text, maxsplit=1)
    summary = paragraphs[0].strip()

    # Collapse newlines within the paragraph
    summary = re.sub(r'\s*\n\s*', ' ', summary)

    if len(summary) > max_len:
        # Cut at last sentence boundary or word boundary
        truncated = summary[:max_len]
        last_period = truncated.rfind('. ')
        if last_period > max_len // 2:
            return truncated[:last_period + 1]
        last_space = truncated.rfind(' ')
        if last_space > 0:
            return truncated[:last_space] + "..."
        return truncated + "..."

    return summary


def _extract_reset_time(lower: str):
    """Parse a reset time out of limit-message wording.

    Returns a datetime (UTC) or None when the text carries no parseable
    reset time.  Shared by parse_usage_limit (account-wide caps) and
    parse_model_limit (model-specific caps) — the CLI uses the same
    "resets ..." wording for both.
    """
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)

    # Pattern: "resets in X hours" / "resets in Xh"
    m = re.search(r'resets?\s+in\s+(\d+)\s*h', lower)
    if m:
        return now + timedelta(hours=int(m.group(1)))

    # Pattern: "resets 12pm" / "resets 3:00 PM" / "resets Mar 20, 12pm"
    m = re.search(
        r'resets?\s+(?:(\w+)\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)',
        lower,
    )
    if m:
        month_str, day_str, hour_str, min_str, ampm = m.groups()
        hour = int(hour_str)
        minute = int(min_str) if min_str else 0
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0

        # Try to use the user's timezone (Europe/Amsterdam) for parsing
        try:
            import zoneinfo
            # TODO: read config.OWNER_TZ instead of repeating the zone here.
            tz = zoneinfo.ZoneInfo("Europe/Amsterdam")
        except Exception:
            tz = timezone.utc

        local_now = datetime.now(tz)

        if month_str and day_str:
            # Explicit date given (e.g., "Mar 20")
            month_map = {
                "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
            }
            month = month_map.get(month_str[:3], local_now.month)
            day = int(day_str)
            reset_local = local_now.replace(
                month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0,
            )
        else:
            # Time only — assume today, or tomorrow if already past
            reset_local = local_now.replace(
                hour=hour, minute=minute, second=0, microsecond=0,
            )
            if reset_local <= local_now:
                reset_local += timedelta(days=1)

        # Convert to UTC
        return reset_local.astimezone(timezone.utc)

    return None


def parse_usage_limit(error_text: str):
    """Detect Claude subscription usage-limit errors and extract reset time.

    Returns a datetime (UTC) when the limit resets, or None if this isn't a
    usage-limit error.  Handles patterns like:
      - "resets 12pm" / "resets 3:00 PM"
      - "resets Mar 20, 12pm"
      - "resets in 2 hours"
    Falls back to 4 hours from now if the limit is detected but the reset
    time can't be parsed (conservative to avoid retry storms).

    NOTE: this also matches MODEL-specific limit wording ("reached your
    Fable 5 limit") — callers that need to distinguish must check
    parse_model_limit FIRST (the runner does).  Matching here is deliberate
    so guards like is_account_unusable_error treat model caps as caps.
    """
    from datetime import datetime, timedelta, timezone

    if not error_text:
        return None
    lower = error_text.lower()
    # Must look like a subscription usage cap (NOT a transient 429 rate limit).
    # Explicit subscription-cap phrases first.
    limit_phrases = ["usage limit", "plan limit", "session limit"]
    looks_like_limit = any(p in lower for p in limit_phrases)
    # Catch-all for CLI wording tweaks: "hit your limit", "reached your
    # Fable 5 limit", "hit your weekly limit", "hit your 5-hour limit",
    # etc. — any words may sit between "hit/reached your" and "limit".
    if not looks_like_limit and re.search(
        r'(?:hit|reached) your\b[\w\s.-]*\blimit', lower,
    ):
        looks_like_limit = True
    # Never treat a transient rate limit as a subscription cap.
    if "rate limit" in lower:
        looks_like_limit = False
    if not looks_like_limit:
        return None

    reset = _extract_reset_time(lower)
    if reset is not None:
        return reset

    # Detected limit but couldn't parse reset time — conservative fallback
    log.warning("Usage limit detected but couldn't parse reset time: %s", error_text[:200])
    return datetime.now(timezone.utc) + timedelta(hours=4)


# Model names that identify a model-specific limit message.  Substring
# match against the captured label ("fable 5" contains "fable").
_MODEL_LIMIT_NAME_HINTS = ("fable", "mythos", "opus", "sonnet", "haiku")

# Label words that mean the cap is account-wide, not model-specific.
# Includes time-window wording ("5-hour limit", "7 day limit") so a general
# cap message can't slip through via the marker fallback below even if the
# CLI someday appends "/usage-credits" to it.
_GENERIC_LIMIT_WORDS = frozenset({
    "usage", "plan", "session", "weekly", "daily", "monthly",
    "hour", "hours", "hourly", "5-hour", "5h", "day", "days",
    "week", "weeks", "month", "months",
})


def parse_model_limit(error_text: str):
    """Detect a MODEL-specific limit, distinct from the account-wide cap.

    The Claude CLI emits e.g. "You've reached your Fable 5 limit. Run
    /usage-credits to continue or switch models with /model." — the
    subscription itself keeps working for other models, so the runner must
    NOT sideline the whole account for this.

    Returns (model_label, reset_at_utc) or None.  When the message carries
    no reset time, falls back to 5 hours (model quotas ride the same block
    cadence; if the real reset is longer, the next attempt just re-detects
    the limit and re-arms the cooldown — self-healing).
    """
    from datetime import datetime, timedelta, timezone

    if not error_text:
        return None
    lower = error_text.lower()
    if "rate limit" in lower:
        return None
    m = re.search(r"(?:reached|hit) your\s+([\w][\w .+-]*?)\s+limit", lower)
    if not m:
        return None
    label = m.group(1).strip()
    # A model name in the label wins outright — "Fable 5 usage limit" is
    # still a MODEL limit even though it contains a generic cap word.
    # Misreading it as account-wide would sideline the whole account and
    # block fallback-model runs for no reason.
    named_model = any(h in label for h in _MODEL_LIMIT_NAME_HINTS)
    if not named_model:
        if set(label.split()) & _GENERIC_LIMIT_WORDS:
            return None  # "usage limit" / "weekly limit" → account-wide cap
        # Unrecognized label — require a model-limit marker ("switch models"
        # / "/usage-credits" only appear in model-limit wording) so a
        # renamed future model still matches.
        if "switch models" not in lower and "/usage-credits" not in lower:
            return None

    reset_at = _extract_reset_time(lower)
    if reset_at is None:
        log.warning(
            "Model limit detected but couldn't parse reset time: %s",
            error_text[:200],
        )
        reset_at = datetime.now(timezone.utc) + timedelta(hours=5)
    return label.title(), reset_at


def is_transient_error(error_text: str) -> bool:
    """Check if an error is transient and worth retrying."""
    if not error_text:
        return False
    lower = error_text.lower()
    transient_patterns = [
        "rate limit",
        "overloaded",
        "connection refused",
        "network",
        "timeout",
        "502",
        "503",
        "529",
        "econnreset",
        "econnrefused",
        "socket hang up",
    ]
    return any(p in lower for p in transient_patterns)


def is_context_thrash_error(error_text: str) -> bool:
    """The CLI aborted because autocompact couldn't hold the context down.

    Verbatim wording from claude.exe (exit 1): "Autocompact is thrashing: the
    context refilled to the limit within 3 turns of the previous compact, 3
    times in a row. A file being read or a tool output is likely too large for
    the context window."

    That counter lives in the CLI *process*, not in the session — a resumed
    session starts from the compact summary with the counter back at zero,
    which is why clicking Retry has always worked.  Deliberately NOT folded
    into is_transient_error: that path sleeps 30s and re-runs blind, whereas
    this one has to resume one specific conversation or it throws away every
    turn of work that led up to the abort.
    """
    if not error_text:
        return False
    lower = error_text.lower()
    return (
        "autocompact is thrashing" in lower
        or "context refilled to the limit" in lower
    )


def is_context_overflow_error(error_text: str) -> bool:
    """The conversation no longer fits and the CLI could not compact it down.

    Verbatim wording from claude (exit 1), both halves joined by the CLI's own
    " \u00b7 ":

        "Prompt is too long \u00b7 automatic compaction failed: summarization
         produced empty response"
        "Prompt is too long \u00b7 automatic compaction failed: API Error: ...
         safeguards flagged this message ..."

    The cousin of ``is_context_thrash_error`` and its exact opposite in what
    the recovery must do.  A thrash counter lives in the CLI *process*, so
    resuming the same conversation clears it.  This lives in the **session**:
    the oversized transcript is on disk, and every resume replays it into the
    same summariser that just failed.  Answering this one with "resume once
    more" wedges the whole thread rather than one run -- which is exactly what
    it did on 2026-09-03, five runs in a row against session 1dbf08aa before
    the user had to abandon the thread by hand.

    Length-guarded for the same reason as ``looks_like_fatal_auth_error``: the
    caller falls back to ``result.result_text`` when ``error_message`` is
    empty, and this repo's own sessions write about this failure constantly.
    A real CLI abort is one line; a work product that merely mentions the
    phrase must never cost a thread its session.
    """
    if not error_text:
        return False
    stripped = error_text.strip()
    if len(stripped) > FATAL_ERROR_MAX_CHARS:
        return False
    lower = stripped.lower()
    return (
        "prompt is too long" in lower
        or "automatic compaction failed" in lower
    )


# An org admin revoked Claude Code for the whole organization.  Verbatim, seen
# 26 times against the klerk account from 2026-09-14 12:06: "Your organization
# has disabled Claude subscription access for Claude Code · Use an Anthropic
# API key instead, or ask your admin to enable access".
#
# Written once because two predicates below read it: the broad "does this
# mention an auth fault?" list, and `is_org_disabled_error`, which picks the
# advice the user is given.  Two copies of the same wording is how the notice
# ends up telling someone to sign in to an account that is signed in fine.
ORG_DISABLED_PHRASES = (
    "disabled claude subscription access",
    "ask your admin to enable access",
)

# The subscription was refused for an unpaid bill.  Verbatim, seen against the
# klerk account from 2026-12-05 17:11 (q-27636 and every run after it):
# "Claude Code can't use your Claude subscription, usually because a payment
# is past due · Pay or renew at https://claude.ai/settings/billing (if you
# just paid, try again shortly), or use an Anthropic API key instead".
#
# Same shape as the org-disable: the CLI reports it as a completed turn, so
# only matching the wording by name sidelines the account.  Missing it left
# klerk in rotation while main was waiting out a usage limit, and every run
# that landed on klerk failed instead of parking for main's reset.  Matched
# after `_fold_apostrophes`, so a curly apostrophe in "can't" counts too.
BILLING_REFUSED_PHRASES = (
    "can't use your claude subscription",
    "payment is past due",
    "settings/billing",
)


def _fold_apostrophes(lower: str) -> str:
    """Curly apostrophes as straight ones, so "can\u2019t" matches "can't"."""
    return lower.replace("\u2019", "'").replace("\u2018", "'")


def is_account_unusable_error(error_text: str) -> bool:
    """Account-level auth/subscription failure (cancelled sub, logged out).

    Distinct from transient blips and usage limits — carries no reset time, so
    the caller applies a fixed cooldown and fails over to another account.
    Transient/network errors and usage caps are explicitly excluded so neither
    can be misread as a dead account.
    """
    if not error_text:
        return False
    lower = error_text.lower()
    patterns = [
        "invalid api key", "/login", "oauth", "token has expired",
        "token expired", "authentication", "unauthorized", "not authorized",
        "no active subscription", "subscription has expired",
        "subscription expired", "credit balance is too low",
        "log in again", "re-authenticate", "please sign in",
        # The org-disable wording (ORG_DISABLED_PHRASES, above) is the case
        # the no-turns heuristic structurally cannot cover, which is why it
        # has to be matched here by name.  The CLI does not abort before turn
        # 1 the way a 401 does: it reports the rejection as a completed turn
        # (num_turns=1) whose result text IS the error, so both halves of
        # "produced nothing and took no turns" are false and the account was
        # never sidelined.  The "graduate the wording once the real
        # cancellation error surfaces" note below never fired either, for the
        # same reason.
        *ORG_DISABLED_PHRASES,
        # A past-due bill (BILLING_REFUSED_PHRASES, above) arrives the same
        # way, as a completed turn, and was missed for the same reason.
        *BILLING_REFUSED_PHRASES,
    ]
    folded = _fold_apostrophes(lower)
    if not any(p in folded for p in patterns):
        return False
    # Matched an auth phrase — but never sideline an account for a transient
    # blip or a usage cap that merely co-mentions one. Guards run only after a
    # match so this predicate stays side-effect-free for non-auth text
    # (parse_usage_limit log-warns when it sees unparseable limit wording).
    return not (is_transient_error(lower) or parse_usage_limit(lower))


# A CLI fatal error is one line — the t-6570 401 was 99 bytes. Anything longer
# is a work product that merely mentions auth, which matters here because this
# bot's own sessions discuss OAuth and 401s constantly.
FATAL_ERROR_MAX_CHARS = 400


def is_org_disabled_error(text: str | None) -> bool:
    """An admin switched Claude Code off for the whole organization.

    A subset of ``looks_like_fatal_auth_error`` that exists only to pick the
    right *advice*.  Every other account-unusable verdict is answered by
    signing in again; this one is answered by an admin re-enabling access, and
    the account is signed in fine the whole time.  Length-guarded like its
    parent, and for the same reason: this file's own comments say the phrase.
    """
    return _short_text_says(text, ORG_DISABLED_PHRASES)


def is_billing_refused_error(text: str | None) -> bool:
    """The subscription was refused because a payment is past due.

    The billing sibling of ``is_org_disabled_error``, and it exists for the
    same reason: to pick the right *advice*.  The account is signed in fine,
    so "sign in again" is the wrong fix; paying the bill is the right one.
    Length-guarded like its sibling, for the same reason.
    """
    return _short_text_says(text, BILLING_REFUSED_PHRASES)


def _short_text_says(text: str | None, phrases: tuple[str, ...]) -> bool:
    """*text* is one CLI-error-sized line containing one of *phrases*.

    The length guard is ``looks_like_fatal_auth_error``'s: anything longer is
    a work product that merely quotes the wording (this file's own comments
    do, and so do this repo's sessions).
    """
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) > FATAL_ERROR_MAX_CHARS:
        return False
    folded = _fold_apostrophes(stripped.lower())
    return any(p in folded for p in phrases)


def looks_like_fatal_auth_error(text: str | None) -> bool:
    """True when *text* is not just about auth, but IS an auth failure.

    ``is_account_unusable_error`` answers "does this mention an auth fault?",
    which is the right question for a captured stderr line and the wrong one
    for a whole run output.  Callers that classify a run — did the account die,
    or did it produce work? — want this stricter form instead, or they will
    misread a session that happened to write about 401s as a dead account.
    """
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) > FATAL_ERROR_MAX_CHARS:
        return False
    return is_account_unusable_error(stripped)


def is_account_agnostic_error(error_text: str) -> bool:
    """Errors switching accounts can't fix — both accounts share model access
    and CLI version (e.g. model unavailable, bad CLI flag).

    Suppresses only the no-turns failover heuristic, NOT a confident
    ``is_account_unusable_error`` match.
    """
    if not error_text:
        return False
    lower = error_text.lower()
    patterns = [
        "currently unavailable", "is unavailable", "model not found",
        "unknown model", "unrecognized arguments", "unknown option",
        "invalid argument", "no such option", "usage:",
        # Our own process-lifetime ceiling.  It used to arrive with no output
        # and no completed turns — the exact shape of "this account fell over
        # instantly" — so without it here, a run that hit the safety net would
        # be handed to the backup account to burn the same hours again. The
        # reap now salvages the last assistant text, which on its own defeats
        # the no-turns heuristic; `num_turns` stays 0 by design. This is the
        # guarantee for the case salvage cannot cover: a run reaped before it
        # ever said anything still has that exact shape.
        # runner._lifetime_kill_result is required to keep the phrase.
        "lifetime limit",
        # A sandboxed repo's run that could not be contained, and the CLI's own
        # words when its sandbox will not start. Both end with no output and no
        # turns, and neither depends on the account. sandbox.REFUSAL_PHRASE and
        # scripts/test_session_sandbox.py pin the first.
        "session sandbox refused this run",
        "sandbox required but unavailable",
        # An un-compactable session (see is_context_overflow_error). Same
        # shape and the same trap: the CLI aborts before the turn does
        # anything, so no output and no completed turns — "this account fell
        # over instantly". Handing it to the backup subscription resumes the
        # same oversized transcript on the same summariser and fails the same
        # way, having spent a second account's quota to learn nothing. The
        # transcript is on disk and belongs to no account.
        "prompt is too long",
        "automatic compaction failed",
        # systemd-run refusing to create the session's scope. Ours, not the
        # account's: the CLI never started, so it has no output and no turns,
        # and the failover heuristic would hand a perfectly good account's
        # work to the backup subscription. Seen on t-8920 when a resume
        # reused the previous attempt's scope name.
        "failed to start transient scope unit",
        "already loaded or has a fragment file",
        # systemd-oomd or the kernel killed the session's scope. The run
        # has no result event, and a session killed early has no turns either,
        # so without this the no-turns heuristic reads the -9 as the account
        # falling over and hands the work to the backup subscription: it did
        # exactly that to t-8999 on 2026-10-08. Memory is the machine's, not
        # the account's. runner._classify_oom_kill is required to keep the
        # phrase.
        "killed by the system's out-of-memory protection",
    ]
    return any(p in lower for p in patterns)


def _friendly_tool(tool: str) -> str:
    """Convert tool names to friendly descriptions."""
    mapping = {
        "Read": "reading files",
        "Glob": "searching files",
        "Grep": "searching code",
        "Edit": "editing code",
        "Write": "writing files",
        "Bash": "running command",
        "WebSearch": "searching web",
        "WebFetch": "fetching page",
        "Task": "delegating task",
        "AskUserQuestion": "asking a question",
    }
    return mapping.get(tool, tool)


def _grep_detail(tool_input: dict) -> str:
    pattern = tool_input.get("pattern", "")
    path = tool_input.get("path", "")
    if pattern and path:
        return f"grep '{pattern[:30]}' in {_short_path(path)}"
    return f"grep '{pattern[:30]}'" if pattern else ""


def _bash_detail(tool_input: dict) -> str:
    desc = tool_input.get("description", "")
    if desc:
        return desc[:60]
    # Don't show raw commands — they're confusing for users
    cmd = tool_input.get("command", "")
    if not cmd:
        return ""
    # Show first line only, truncated, no multiline scripts
    first_line = cmd.split("\n")[0].strip()
    if len(first_line) > 40 or not first_line:
        return "running command"
    return f"$ {first_line}"


def _ask_detail(tool_input: dict) -> str:
    q = format_ask_question(tool_input)
    first = q.splitlines()[0] if q else ""
    first = first.replace("**", "").strip()
    return f"question: {first[:60]}" if first else "asking a question"


def _field_detail(field: str, render: Callable[[str], str]) -> Callable[[dict], str]:
    """A detail built from one input field, or '' when the field is empty."""
    def detail(tool_input: dict) -> str:
        value = tool_input.get(field, "")
        return render(value) if value else ""
    return detail


_TOOL_DETAILS = {
    "Read": _field_detail("file_path", lambda v: f"reading {_short_path(v)}"),
    "Glob": _field_detail("pattern", lambda v: f"glob {v}"),
    "Grep": _grep_detail,
    "Edit": _field_detail("file_path", lambda v: f"editing {_short_path(v)}"),
    "Write": _field_detail("file_path", lambda v: f"writing {_short_path(v)}"),
    "Bash": _bash_detail,
    "WebSearch": _field_detail("query", lambda v: f"searching '{v[:40]}'"),
    "WebFetch": _field_detail("url", lambda v: f"fetching {v[:50]}"),
    "Task": _field_detail("description", lambda v: f"task: {v[:40]}"),
    "AskUserQuestion": _ask_detail,
}


def _tool_detail(tool: str, tool_input: dict) -> str:
    """Extract verbose detail from tool input. Returns '' if no specific detail."""
    if not isinstance(tool_input, dict) or not tool_input:
        return ""
    detail = _TOOL_DETAILS.get(tool)
    return detail(tool_input) if detail else ""


def _short_path(path: str) -> str:
    """Shorten a file path for progress display."""
    if not path:
        return ""
    parts = path.replace("\\", "/").split("/")
    if len(parts) <= 2:
        return path
    return "/".join(parts[-2:])
