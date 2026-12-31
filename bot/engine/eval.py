"""Session evaluation — heuristic checks and chain-level analysis.

Runs after every completed instance (in finalize_run) and after every
autopilot chain completes. Produces structured eval data in data/evals/.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from bot import config
from bot.fsutil import atomic_write_json
from bot.claude.types import Instance, InstanceOrigin
from bot.platform.blocks import blocks
from bot.platform.formatting import collapse_bot_directives

log = logging.getLogger(__name__)

EVALS_DIR: Path = config.DATA_DIR / "evals"

# --- Data model ---


@dataclass
class EvalFlag:
    """A single issue detected in a session."""
    category: str       # "tool_hygiene", "narration", "claim_grounding",
                        # "efficiency", "constraint_violation", "critical_pass"
    severity: str       # "info", "warning", "issue"
    message: str
    evidence: str = ""

    def to_dict(self) -> dict:
        d: dict = {"category": self.category, "severity": self.severity,
                    "message": self.message}
        if self.evidence:
            d["evidence"] = self.evidence
        return d

    @classmethod
    def from_dict(cls, d: dict) -> EvalFlag:
        return cls(
            category=d["category"], severity=d["severity"],
            message=d["message"], evidence=d.get("evidence", ""),
        )


@dataclass
class SessionEval:
    """Evaluation of a single instance."""
    instance_id: str
    repo: str
    origin: str
    mode: str
    flags: list[EvalFlag] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    evaluated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "repo": self.repo,
            "origin": self.origin,
            "mode": self.mode,
            "flags": [f.to_dict() for f in self.flags],
            "metrics": self.metrics,
            "evaluated_at": self.evaluated_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> SessionEval:
        return cls(
            instance_id=d["instance_id"],
            repo=d.get("repo", ""),
            origin=d.get("origin", ""),
            mode=d.get("mode", ""),
            flags=[EvalFlag.from_dict(f) for f in d.get("flags", [])],
            metrics=d.get("metrics", {}),
            evaluated_at=d.get("evaluated_at", ""),
        )


@dataclass
class ChainEval:
    """Evaluation of a full autopilot chain."""
    chain_id: str
    repo: str
    topic: str
    steps_completed: list[str] = field(default_factory=list)
    steps_expected: list[str] = field(default_factory=list)
    total_cost: float = 0.0
    total_duration_ms: int = 0
    total_turns: int = 0
    revision_loops: int = 0
    code_review_rounds: int = 0
    deferred_count: int = 0
    outcome: str = ""       # "merged", "merge_stopped", "discarded", "abandoned", "failed", "needs_input", "review_did_not_converge", "release_cut_off", "release_untagged", "interrupted"
    intervention: bool = False
    session_evals: list[str] = field(default_factory=list)
    flags: list[EvalFlag] = field(default_factory=list)
    evaluated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "chain_id": self.chain_id,
            "repo": self.repo,
            "topic": self.topic,
            "steps_completed": self.steps_completed,
            "steps_expected": self.steps_expected,
            "total_cost": self.total_cost,
            "total_duration_ms": self.total_duration_ms,
            "total_turns": self.total_turns,
            "revision_loops": self.revision_loops,
            "code_review_rounds": self.code_review_rounds,
            "deferred_count": self.deferred_count,
            "outcome": self.outcome,
            "intervention": self.intervention,
            "session_evals": self.session_evals,
            "flags": [f.to_dict() for f in self.flags],
            "evaluated_at": self.evaluated_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> ChainEval:
        return cls(
            chain_id=d["chain_id"],
            repo=d.get("repo", ""),
            topic=d.get("topic", ""),
            steps_completed=d.get("steps_completed", []),
            steps_expected=d.get("steps_expected", []),
            total_cost=d.get("total_cost", 0.0),
            total_duration_ms=d.get("total_duration_ms", 0),
            total_turns=d.get("total_turns", 0),
            revision_loops=d.get("revision_loops", 0),
            code_review_rounds=d.get("code_review_rounds", 0),
            deferred_count=d.get("deferred_count", 0),
            outcome=d.get("outcome", ""),
            intervention=d.get("intervention", False),
            session_evals=d.get("session_evals", []),
            flags=[EvalFlag.from_dict(f) for f in d.get("flags", [])],
            evaluated_at=d.get("evaluated_at", ""),
        )


# --- Prompt-cache accounting ---

# Below this share of reused prefix, a resumed session is paying close to full
# price for context it already sent — the signal that something upstream (a
# volatile block near the front of the prompt, a rebuilt system prompt) is
# invalidating the cached prefix.
LOW_CACHE_HIT_RATE = 0.5


def cache_hit_rate(inst: Instance) -> float | None:
    """Share of this run's prompt tokens served from the prompt cache.

    ``None`` means "we have no cache accounting for this run", which must not
    be flattened into 0.0 and read back as a cache miss. Two cases produce it:

    * the run reported no prompt tokens at all (errored before the first
      request, or a provider that doesn't report usage), and
    * both cache counters are zero while uncached input is not. Every request
      that carries a cache breakpoint either writes or reads, so all-zero
      counters mean the numbers never arrived, not that nothing was cached.
      Measured on 253 persisted instances: 3 sit in exactly this state, and
      each one recorded 69k-167k of context — plainly served from cache. They
      would otherwise have reported a fabricated 0% and, on a resume, tripped
      the low-reuse flag below with a finding the raw records don't support.

    A genuine total miss (a resume past the cache TTL, which rewrites the whole
    prefix) still has a positive cache-write count, so it returns 0.0 and does
    flag — which is the case the flag exists for.

    Note on scale: the cache counters are session totals summed across every
    assistant call, while ``input_tokens`` is the final result event's figure.
    Measured on real transcripts, uncached input runs about 2 tokens per call
    (~2.1k summed over 506 calls) against 53M of cache reads, so the mixed
    scale moves the ratio by <0.01 percentage points. Not worth a second token
    field to reconcile; recorded here so it needn't be re-derived.
    """
    read = inst.cache_read_tokens or 0
    written = inst.cache_creation_tokens or 0
    if read <= 0 and written <= 0:
        return None
    total = read + written + (inst.input_tokens or 0)
    if total <= 0:
        return None
    return round(read / total, 3)


# --- Per-instance heuristic checks ---

def evaluate_instance(inst: Instance) -> SessionEval:
    """Run all heuristic checks on a completed instance.

    Reads the result text from ``inst.result_file`` so callers don't need
    to keep the RunResult around — the Instance is the single source of
    truth for everything eval needs.
    """
    if not config.EVAL_ENABLED:
        return SessionEval(instance_id=inst.id, repo=inst.repo_name,
                           origin=inst.origin.value, mode=inst.mode)

    ev = SessionEval(
        instance_id=inst.id,
        repo=inst.repo_name,
        origin=inst.origin.value,
        mode=inst.mode,
        metrics={
            "turns": inst.num_turns,
            "input_tokens": inst.input_tokens,
            "output_tokens": inst.output_tokens,
            "cache_read_tokens": inst.cache_read_tokens,
            "cache_creation_tokens": inst.cache_creation_tokens,
            "cache_hit_rate": cache_hit_rate(inst),
            "resumed_session": inst.resumed_session,
            "cost": inst.cost_usd,
            "duration_ms": inst.duration_ms,
        },
        evaluated_at=datetime.now(timezone.utc).isoformat(),
    )

    text = inst.read_result_text()
    if text:
        ev.flags.extend(_check_narration(inst, text))
        ev.flags.extend(_check_form(inst, text))
        ev.flags.extend(_check_claim_grounding(inst, text))
        ev.flags.extend(_check_copy_block_wrapping(inst, text))
        ev.flags.extend(_check_unarmed_promise(inst, text))
        ev.flags.extend(_check_unoffered_choice(inst, text))
        ev.flags.extend(_check_review_prior_attempts(inst, text))
        ev.flags.extend(_check_chain_prior_attempts(inst, text))
        ev.flags.extend(_check_critical_pass(inst, text))
    ev.flags.extend(_check_efficiency(inst))

    _save_eval(ev)
    return ev


# --- Heuristic checks ---

# There is deliberately no tool-hygiene check here any more, and adding one
# back would be wrong rather than merely noisy.
#
# It flagged every Bash command that read a file (`cat`, `head`, `sed -n`) or
# searched (`grep`, `find`) as "should use the Read/Grep tool". But the Claude
# provider extends every CLI invocation with `--permission-mode
# bypassPermissions` unconditionally (`bot/claude/provider.py`, the "always
# bypass" line -- a non-interactive bot cannot answer permission prompts), and
# Claude Code's own bypass-permissions system text instructs the session to
# prefer Bash for reading and searching, falling back to the dedicated tools
# only when Bash cannot do the job.
#
# So the check penalised behaviour the harness itself requires, on every run
# this bot has ever started. It also fired per command rather than per session:
# over the 30 days to 2026-09-08 it produced 47,319 "Bash used for file
# reading" and 25,754 "Bash used for search" flags out of ~76,000 total, which
# buried every other finding. `tool_hygiene` is retired below so the flags
# already on disk stay out of future digests too.


def _check_narration(inst: Instance, text: str) -> list[EvalFlag]:
    """Did Claude narrate tool usage? (CHAT_APP_CONSTRAINT compliance)"""
    flags: list[EvalFlag] = []
    tools = set(inst.tools_used)

    # Edit/Write used but result doesn't describe what changed
    code_tools = {"Edit", "Write", "NotebookEdit"}
    used_code_tools = code_tools & tools
    if used_code_tools:
        narration_patterns = [
            r"(?i)(changed|updated|modified|added|removed|edited|rewrote|renamed)",
            r"(?i)(here'?s what|the change|diff|before.?after)",
            r"(?i)(now (accepts|returns|uses|filters|handles|includes))",
        ]
        has_narration = any(re.search(p, text) for p in narration_patterns)
        if not has_narration:
            flags.append(EvalFlag(
                category="narration", severity="warning",
                message="Code changes made but result doesn't describe what changed",
                evidence=f"Tools: {', '.join(sorted(used_code_tools))}",
            ))

    # Read/Grep used but very short response — may not be sharing findings
    read_tools = {"Read", "Grep", "Glob"}
    if read_tools & tools and len(text) < 50 and inst.origin == InstanceOrigin.DIRECT:
        flags.append(EvalFlag(
            category="narration", severity="info",
            message="Files read/searched but very short response — may be missing context for user",
        ))

    return flags


# Past this an answer has to be built so that its first lines are enough. The
# length itself is no longer judged: the prompt gives no number, and a long
# answer that folds under its headings costs the reader nothing.
_LONG_ANSWER_CHARS = 2500
_LONG_OPENING_CHARS = 600
_OPENS_BADLY = {"title": "a heading", "item": "a list", "table": "a table", "fence": "a code block"}


def _check_form(inst: Instance, text: str) -> list[EvalFlag]:
    """Do the first lines of a long answer stand on their own, with headings after them?"""
    text = collapse_bot_directives(text).strip()
    if len(text) <= _LONG_ANSWER_CHARS:
        return []
    found = blocks(text)
    first = found[0]
    if first.kind in _OPENS_BADLY:
        wrong = f"opens with {_OPENS_BADLY[first.kind]} instead of the answer"
    elif len(text[first.start:first.end].strip()) > _LONG_OPENING_CHARS:
        wrong = "opens with a paragraph too long to take in at once"
    elif not any(b.kind == "title" for b in found):
        wrong = "has no headings to fold under"
    else:
        return []
    return [EvalFlag(category="constraint_violation", severity="info",
                     message=f"Long answer {wrong}")]


# --- Copy-paste block wrapping (WORKING_CONTEXT / Formatting) ---
#
# Discord soft-wraps a long line to the phone's width on its own. A session
# that hard-wraps the line *itself* bakes real newlines into whatever the user
# pastes into their mail client, and they have to strip every one by hand.
#
# The signal is deliberately narrow: a line that stops on a word and is
# continued by a lowercase word on the next line is a wrap, not a sentence
# break. Nothing here rewrites the text -- a mechanical unwrap cannot tell an
# email paragraph from real code, a table or a diff, so this only reports.

_FENCE_RE = re.compile(r"```([^\n`]*)\n(.*?)```", re.DOTALL)

# A tagged fence is asserting "this is code"; only these tags are prose.
_PROSE_FENCE_TAGS = {"", "text", "txt", "plain", "email", "markdown", "md"}

# Any of these on a line is enough to call it code rather than prose. English
# keywords are deliberately absent: "if", "for", "from" and "return" are also
# ordinary words, and matching them would read every English draft as code.
# Nothing here needs to match a leading "#" or ">" either -- _is_prose_line has
# already dropped those lines before this is asked.
_CODEY_RE = re.compile(
    r"(?:=|;|\{|\}|\(\)|->|=>|::|\|\||&&|^\s*\$|"
    r"\b(?:def|import|function|const|npm|pip|sudo|chmod)\b)"
)

# Above this share of code-ish lines the fence is code, and its short lines
# are load-bearing. Ordinary prose trips _CODEY_RE only on stray punctuation.
_CODEY_SHARE = 0.2

# A hard-wrapped block is short by construction. A block whose longest prose
# line is past this was never reflowed to fit a phone.
_WRAP_WIDTH_CEILING = 78

# One mid-sentence break is a typo; three is a policy.
_MIN_WRAP_EVENTS = 3

# Prose punctuates sentences and uses long-ish lines. A block of shell commands
# does neither, and each command starting with a lowercase word would otherwise
# read as a continuation of the one above it.
#
# The sentence test looks for terminal punctuation ANYWHERE on the line, not at
# the end of it. A hard-wrapped paragraph almost never ends a line on a period
# -- that is the whole shape of the defect -- so an end-of-line test would miss
# every case it exists to catch. "file.py stop" is not a sentence end: the
# period has to be followed by whitespace.
_SENTENCE_RE = re.compile(r"[.!?](?:\s|$)")
_MIN_SENTENCE_LINES = 2
_MIN_WORDS_PER_LINE = 5.0


def _is_prose_line(line: str) -> bool:
    """Is this a candidate wrapped line, rather than structure?"""
    if not line.strip():
        return False
    if line[:1].isspace():          # indentation -> code, or a nested block
        return False
    if line.lstrip()[:1] in "-*#>|+":  # list item / heading / quote / table
        return False
    return len(line.split()) >= 3


# A wrap stops on a word (or a comma); code stops on punctuation.
_CONTINUES_RE = re.compile(r"[\w,]$")


def _wrap_events(lines: list[str]) -> int:
    """Count lines continued by a lowercase word on the next line.

    Takes the body already split, so this and the guards above can never
    disagree about where the lines are.
    """
    events = 0
    for cur, nxt in zip(lines, lines[1:]):
        if not _is_prose_line(cur) or not _is_prose_line(nxt):
            continue
        if not _CONTINUES_RE.search(cur):
            continue
        first = nxt.lstrip()[:1]
        if first.isalpha() and first.islower():
            events += 1
    return events


def _check_copy_block_wrapping(inst: Instance, text: str) -> list[EvalFlag]:
    """Did Claude hard-wrap a block the user is meant to copy and paste?"""
    flags: list[EvalFlag] = []

    for tag, body in _FENCE_RE.findall(text):
        if tag.strip().lower() not in _PROSE_FENCE_TAGS:
            continue
        # splitlines(), not split("\n"): a result file written with CRLF would
        # otherwise leave a "\r" on every line, so no line would ever end on a
        # word and the check would go silently dead.
        lines = body.splitlines()
        prose = [ln for ln in lines if _is_prose_line(ln)]
        # N wrap events need N+1 prose lines, so this cannot hide a real one.
        if len(prose) < _MIN_WRAP_EVENTS + 1:
            continue
        if max(len(ln) for ln in prose) > _WRAP_WIDTH_CEILING:
            continue
        codey = sum(1 for ln in prose if _CODEY_RE.search(ln))
        if codey / len(prose) > _CODEY_SHARE:
            continue
        if sum(1 for ln in prose if _SENTENCE_RE.search(ln)) < _MIN_SENTENCE_LINES:
            continue
        if sum(len(ln.split()) for ln in prose) / len(prose) < _MIN_WORDS_PER_LINE:
            continue
        events = _wrap_events(lines)
        if events < _MIN_WRAP_EVENTS:
            continue
        flags.append(EvalFlag(
            category="constraint_violation", severity="warning",
            message=(
                f"Copy-paste block is hard-wrapped ({events} lines break "
                f"mid-sentence) — the paste carries stray newlines"
            ),
            evidence=" / ".join(prose[:2])[:120],
        ))

    return flags


def _check_unarmed_promise(inst: Instance, text: str) -> list[EvalFlag]:
    """Did Claude promise to report back without arming a watch or a self-wake?

    The runtime already recovers from this (``lifecycle.check_wake_request``
    re-invokes the session with ``_PROMISE_NUDGE_PROMPT``), but a recovery that
    fires often is a prompt problem, not a runtime one — so it is counted here
    and attributed to ``WAKE_GUIDANCE``, the block that is supposed to make the
    session arm the directive in the first place.

    Judged from the result text alone, using the production predicates so the
    two can't drift. It has to be: ``evaluate_instance`` runs inside
    ``finalize_run``, which is *before* ``check_wake_request``, so the runtime's
    own decision does not exist yet and scheduler state would be read one tick
    early.

    Two known blind spots, both erring toward silence:

    * A turn that promises while a watch armed on an EARLIER turn is still
      running is fine, and the runtime stands its nudge down for exactly that
      reason — but the store is not consulted here, so such a turn is flagged.
    * A worktree build never gets ``WAKE_GUIDANCE`` injected and cannot arm
      anything, so attributing a promise there to that block would be wrong;
      those are skipped outright, matching the runtime's own branch gate.
    """
    # Local: lifecycle imports eval (to run this), so the dependency stays
    # one-directional at module scope.
    from bot.engine.lifecycle import (
        armed_a_directive,
        promise_evidence,
        promises_continuation,
    )

    if inst.branch:
        return []
    if not promises_continuation(text) or armed_a_directive(text):
        return []
    return [EvalFlag(
        category="constraint_violation", severity="issue",
        message=(
            "Promised to report back later but armed no self-wake or watch — "
            "the thread had nothing to resume it"
        ),
        evidence=promise_evidence(text),
    )]


# "Keep X, or rename it?" / "A or B?" / "Should I X or Y?": an either/or with
# fixed answers, the shape a /choices row is for.
_EITHER_OR_RE = re.compile(r"\b(?:or|either)\b", re.IGNORECASE)


# A reply's closing paragraph that is a directive or a fence, not prose.
_DIRECTIVE_STARTS = ("```", "~~~", "[BOT_CMD")


def _paragraphs(text: str | None) -> list[str]:
    """A reply's paragraphs, with every ~~~ body blanked first.

    Masking keeps a blank line inside a /chain plan or /spawn brief from
    making the body's last paragraph look like the reply's own closing words.
    """
    from bot.textutil import mask_tilde_bodies
    masked = mask_tilde_bodies((text or "").strip())
    return [p.strip() for p in re.split(r"\n\s*\n", masked) if p.strip()]


def _check_unoffered_choice(inst: Instance, text: str) -> list[EvalFlag]:
    """Did a chat reply end on an either/or question without offering buttons?

    Flag only, never acted on: it measures whether the /choices rule in
    BOT_CONTEXT lands. Judged from the raw text, since ``evaluate_instance``
    runs inside ``finalize_run``, before any offer is recorded. Workflow
    steps and builds are skipped: their cards carry their own buttons.
    """
    from bot.claude.types import InstanceOrigin
    from bot.engine.directives.choices import has_choices_directive

    # A quiet hours turn was told not to ask at all (config.QUIET_HOURS_BLOCK),
    # so a missing button is not a miss there. Whether it asked anyway is a
    # separate flag, owned by that block.
    if getattr(inst, "quiet_hours", False):
        return _check_quiet_question(text)
    if inst.branch or inst.origin != InstanceOrigin.DIRECT:
        return []
    if has_choices_directive(text):
        return []
    paras = _paragraphs(text)
    if not paras:
        return []
    last = paras[-1]
    if last.startswith(_DIRECTIVE_STARTS) or not last.rstrip("*_ ").endswith("?"):
        return []
    question = last.splitlines()[-1]
    if not _EITHER_OR_RE.search(question):
        return []
    return [EvalFlag(
        category="unoffered_choice", severity="info",
        message="Ended on an either/or question without /choices buttons",
        evidence=question[-120:],
    )]


def _check_quiet_question(text: str) -> list[EvalFlag]:
    """Did a quiet hours turn still end on a question? Flag only.

    Some are right (a missing key, deleting data), so this is info severity:
    it measures whether the quiet hours block lands, not a rule break.
    """
    paras = _paragraphs(text)
    # Directives and their (masked) bodies sit after the prose; skip them.
    while paras and paras[-1].startswith(_DIRECTIVE_STARTS):
        paras.pop()
    if not paras:
        return []
    last = paras[-1]
    if not last.rstrip("*_ ").endswith("?"):
        return []
    return [EvalFlag(
        category="quiet_question", severity="info",
        message="Quiet hours turn ended on a question",
        evidence=last.splitlines()[-1][-120:],
    )]


_PRIOR_ATTEMPTS_RE = re.compile(r"^\s*PRIOR_ATTEMPTS\s*:", re.MULTILINE)
# Tolerates the heading, list and bold wrappers a plan body is often written
# in. A heading may drop the colon; a plain line may not.
_PLAN_PRIOR_ATTEMPTS_RE = re.compile(
    r"^\s*(?:#{1,6}\s*(?:\*\*)?prior attempts\b"
    r"|(?:[-*]\s+)?(?:\*\*)?prior attempts(?:\*\*)?\s*:)",
    re.IGNORECASE | re.MULTILINE,
)


def _check_review_prior_attempts(inst: Instance, text: str) -> list[EvalFlag]:
    """Was a plan review handed git history and silent about what it found?

    `PRIOR_ATTEMPTS:` is the one place a review has to commit to an answer
    about earlier attempts, "none" included, so its absence means the history
    block was not read rather than read and found empty. Only judged when the
    block was actually in the prompt and the review produced its status block
    at all: a review that stopped to ask a question has no status block, and
    that is a different failure with its own handling.
    """
    from bot.engine import prior_art
    from bot.engine.step_parse import _REVIEW_STATUS_RE

    if inst.origin != InstanceOrigin.REVIEW_PLAN:
        return []
    if prior_art.PRIOR_ART_MARKER not in (inst.prompt or ""):
        return []
    m = _REVIEW_STATUS_RE.search(text)
    if not m or _PRIOR_ATTEMPTS_RE.search(m.group(1)):
        return []
    return [EvalFlag(
        category="constraint_violation", severity="issue",
        message=(
            "Plan review got prior history but reported no PRIOR_ATTEMPTS line"
        ),
        evidence=m.group(1).strip()[:120],
    )]


def _check_chain_prior_attempts(inst: Instance, text: str) -> list[EvalFlag]:
    """Did a real /chain go out with a plan that never says what was tried?

    Parsed with the dispatcher's own `_extract_chain_directive`, so a quoted
    example, or a /chain inside another block's body, is exactly as invisible
    here as it is to the bot. An origin whose directives are never dispatched
    is skipped for the same reason: its /chain launched nothing.
    """
    from bot.engine.directives.chain import _extract_chain_directive
    from bot.engine.lifecycle import _NO_DIRECTIVE_ORIGINS

    if inst.origin in _NO_DIRECTIVE_ORIGINS:
        return []
    parsed = _extract_chain_directive(text)
    if not parsed or not parsed[1]:
        return []
    if _PLAN_PRIOR_ATTEMPTS_RE.search(parsed[1]):
        return []
    return [EvalFlag(
        category="constraint_violation", severity="issue",
        message="Emitted /chain with a plan that has no 'Prior attempts:' line",
        evidence=parsed[1].strip().splitlines()[0][:120],
    )]


# A reply asking the user to approve what it just proposed. Scanned only near
# the end of the reply, where the ask lives, so prose that merely discusses a
# "say go" habit earlier in the reply is not mistaken for one.
_APPROVAL_ASK_RE = re.compile(
    r"\bsay\s+[\"'*“‘]*go\b"
    r"|\bwant me to\s+(?:start|build|do|ship|go)\b"
    r"|\bshall i\b"
    r"|\bshould i\s+(?:start|proceed|build|go ahead)\b",
    re.IGNORECASE,
)
# The one line CRITICAL_PASS asks for. Tolerates a bullet, quote or bold wrapper.
_CHECKED_LINE_RE = re.compile(
    r"^\s*(?:[-*>]\s+)?(?:\*\*|__)?checked(?:\*\*|__)?\s*:",
    re.IGNORECASE | re.MULTILINE,
)
_ASK_TAIL_PARAGRAPHS = 3
# Code fences and inline code spans: a drafted message or a quoted log line
# can say "shall I" without the reply asking anything.
_CODE_SPAN_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)


def _check_critical_pass(inst: Instance, text: str) -> list[EvalFlag]:
    """Did a chat reply ask for approval of a proposal it never checked?

    ``CRITICAL_PASS`` asks every proposal to carry one "Checked:" line naming
    what was tested and dropped. A proposal that asks the user to say go
    without it skipped the pass, and the user ends up asking "is this the most
    proper way?" by hand. Runs only for the steps whose guidance carries the
    block, so moving the block moves the check with it. An ask quoted inside a
    ``~~~`` body (a /chain plan, a /spawn brief), a code fence or an inline
    code span is invisible, and directive lines are dropped before the tail is
    taken so a trailing directive cannot push the ask out of view. Quoted
    phrases are kept: the real ask is usually written ``Say "go"``.
    """
    from bot.textutil import mask_tilde_bodies

    step = inst.origin.value if inst.origin else "direct"
    if config.CRITICAL_PASS not in config.WORKFLOW_GUIDANCE.get(step, ""):
        return []
    masked = _CODE_SPAN_RE.sub(" ", mask_tilde_bodies(text))
    if _CHECKED_LINE_RE.search(masked):
        return []
    lines = [ln for ln in masked.splitlines()
             if not ln.lstrip().startswith(("[BOT_CMD:", "~~~"))]
    paragraphs = [p for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
    tail = "\n\n".join(paragraphs[-_ASK_TAIL_PARAGRAPHS:])
    m = _APPROVAL_ASK_RE.search(tail)
    if not m:
        return []
    start = max(0, m.start() - 60)
    return [EvalFlag(
        category="critical_pass", severity="warning",
        message=(
            "Asked the user to approve a proposal with no 'Checked:' line, "
            "so the critical pass was skipped"
        ),
        evidence=" ".join(tail[start:m.end() + 40].split())[:120],
    )]


def _check_claim_grounding(inst: Instance, text: str) -> list[EvalFlag]:
    """Did Claude make claims it couldn't verify? (HONESTY_CONSTRAINT)"""
    flags: list[EvalFlag] = []
    tools = set(inst.tools_used)

    # URLs in output but no WebFetch/WebSearch used
    urls = re.findall(r'https?://\S+', text)
    if urls and "WebFetch" not in tools and "WebSearch" not in tools:
        flags.append(EvalFlag(
            category="claim_grounding", severity="warning",
            message=f"Response contains {len(urls)} URL(s) but WebFetch/WebSearch not used",
            evidence=urls[0][:80],
        ))

    # "I verified/confirmed" without verification tools
    verification_claims = re.findall(
        r'(?i)\bI (?:verified|confirmed|checked|tested|validated)\b', text,
    )
    verification_tools = {"Bash", "WebFetch", "Read", "Grep"}
    if verification_claims and not (verification_tools & tools):
        flags.append(EvalFlag(
            category="claim_grounding", severity="issue",
            message="Claims verification but no verification tools were used",
            evidence=verification_claims[0],
        ))

    return flags


def _check_efficiency(inst: Instance) -> list[EvalFlag]:
    """Turn count and token efficiency."""
    flags: list[EvalFlag] = []

    # High turns for a query
    if inst.origin == InstanceOrigin.DIRECT and inst.num_turns > 15:
        flags.append(EvalFlag(
            category="efficiency", severity="warning",
            message=f"Query took {inst.num_turns} turns (expected <15)",
        ))

    # High turns for a build
    if inst.origin == InstanceOrigin.BUILD and inst.num_turns > 30:
        flags.append(EvalFlag(
            category="efficiency", severity="warning",
            message=f"Build took {inst.num_turns} turns (expected <30)",
        ))

    # Bloated context: high input:output ratio
    if inst.input_tokens and inst.output_tokens:
        ratio = inst.input_tokens / max(inst.output_tokens, 1)
        if ratio > 50:
            flags.append(EvalFlag(
                category="efficiency", severity="info",
                message=f"Token ratio {ratio:.0f}:1 input:output — context may be bloated",
            ))

    # Prompt-cache reuse — only meaningful on a resume.  A fresh spawn has no
    # prefix to hit, so flagging it would be pure noise.
    if inst.resumed_session:
        rate = cache_hit_rate(inst)
        if rate is not None and rate < LOW_CACHE_HIT_RATE:
            # Two causes look identical from here: a prefix that changes
            # between turns, and a thread left idle past the cache TTL. Say so
            # rather than pointing the reader at the first one as if it were
            # established — a single low reading is not evidence of a bug.
            flags.append(EvalFlag(
                category="efficiency", severity="info",
                message=(
                    f"Low prompt-cache reuse on resume ({rate * 100:.0f}% of prompt "
                    f"tokens cached) — either the cached prefix is changing "
                    f"between turns or the thread sat idle past the cache TTL"
                ),
                evidence=(
                    f"{inst.cache_read_tokens} cache-read, "
                    f"{inst.cache_creation_tokens} cache-write, "
                    f"{inst.input_tokens} uncached input"
                ),
            ))

    return flags


# --- Chain-level evaluation ---

def evaluate_chain(
    store,
    root_id: str,
    steps_expected: list[str],
    steps_completed: list[str],
    instances: list[Instance],
    outcome: str,
    intervention: bool = False,
) -> ChainEval:
    """Evaluate a completed autopilot chain."""
    if not config.EVAL_ENABLED:
        return ChainEval(chain_id=root_id, repo="", topic="")

    total_cost = sum(i.cost_usd or 0 for i in instances)
    total_duration = sum(i.duration_ms or 0 for i in instances)
    total_turns = sum(i.num_turns for i in instances)

    # Count revision/review loops from the store — the instances list only
    # contains one result per top-level step, but _review_plan_loop and
    # on_review_code internally spawn multiple sub-instances.
    # The plan check's reviewer comes first and has a session of its own.
    session_id = next(
        (i.session_id for i in instances if i.origin != InstanceOrigin.PLAN_CHECK), None,
    )
    all_session_insts = (
        [i for i in store.list_instances(all_=True) if i.session_id == session_id]
        if session_id else instances
    )
    revision_loops = sum(
        1 for i in all_session_insts if i.origin == InstanceOrigin.APPLY_REVISIONS
    )
    code_review_rounds = sum(
        1 for i in all_session_insts if i.origin == InstanceOrigin.REVIEW_CODE
    )
    verify_rounds = sum(
        1 for i in all_session_insts if i.origin == InstanceOrigin.VERIFY
    )

    deferred_count = 0
    if instances:
        deferred_count = len(instances[-1].deferred_revisions)

    root = store.get_instance(root_id)
    topic = root.prompt[:100] if root else ""
    repo = root.repo_name if root else ""

    ev = ChainEval(
        chain_id=root_id,
        repo=repo,
        topic=topic,
        steps_completed=steps_completed,
        steps_expected=steps_expected,
        total_cost=total_cost,
        total_duration_ms=total_duration,
        total_turns=total_turns,
        revision_loops=revision_loops,
        code_review_rounds=code_review_rounds,
        deferred_count=deferred_count,
        outcome=outcome,
        intervention=intervention,
        session_evals=[i.id for i in instances],
        evaluated_at=datetime.now(timezone.utc).isoformat(),
    )

    # Chain-level flags
    if revision_loops >= 3:
        ev.flags.append(EvalFlag(
            category="efficiency", severity="warning",
            message=f"Plan needed {revision_loops} revision rounds — prompt may be under-specified",
        ))
    if code_review_rounds >= 3:
        ev.flags.append(EvalFlag(
            category="efficiency", severity="warning",
            message=f"Code review looped {code_review_rounds} times — review prompt may be too strict",
        ))
    # Off with the dollar gates: on a subscription the recorded cost is a
    # notional API-price figure, and an ordinary chain runs well past $1 of
    # it, so this would flag every chain and bury the flags that mean
    # something. The figure itself is still recorded in total_cost.
    if config.COST_GATES_ENFORCE and total_cost and total_cost > 1.0:
        ev.flags.append(EvalFlag(
            category="efficiency", severity="issue",
            message=f"Chain cost ${total_cost:.2f} — unusually expensive",
        ))
    if verify_rounds >= 2:
        ev.flags.append(EvalFlag(
            category="test_failure", severity="warning",
            message=f"Verification needed {verify_rounds} rounds — code had runtime issues",
        ))

    _save_chain_eval(ev)
    return ev


# --- Persistence ---

def _write_eval(name: str, data: dict) -> None:
    """Write one eval file into data/evals/. A failure costs the file, never the run."""
    try:
        atomic_write_json(EVALS_DIR / name, data, ensure_ascii=False)
    except Exception:
        log.debug("Failed to save eval %s", name, exc_info=True)


def _save_eval(ev: SessionEval) -> None:
    _write_eval(f"{ev.instance_id}.json", ev.to_dict())


def _save_chain_eval(ev: ChainEval) -> None:
    _write_eval(f"chain-{ev.chain_id}.json", ev.to_dict())


def _read_evals(pattern: str, since_hours: int, from_dict, skip=()):  # noqa: ANN001, ANN202
    """Parse every eval file matching ``pattern`` modified in the last N hours.

    A file that will not parse is skipped, not fatal: one torn write must not
    blank a whole report.
    """
    if not EVALS_DIR.exists():
        return []
    cutoff = datetime.now(timezone.utc).timestamp() - (since_hours * 3600)
    out = []
    for path in EVALS_DIR.glob(pattern):
        if path.name.startswith(skip) or path.stat().st_mtime < cutoff:
            continue
        try:
            out.append(from_dict(json.loads(path.read_text(encoding="utf-8"))))
        except Exception:
            continue
    return out


def load_evals(since_hours: int = 24) -> list[SessionEval]:
    """Load session evals from the last N hours."""
    return _read_evals("*.json", since_hours, SessionEval.from_dict,
                       skip=("chain-", "weekly-"))


# --- Digest / attribution ---
#
# `/report` already counted these files, but only as volume — "125 flags" says
# nothing about what to change. A recurring flag is evidence that a specific
# piece of the system prompt is not doing its job, so each flag is attributed
# to the block that was supposed to prevent it. Anything without a clear owner
# is reported as unattributed rather than guessed at.
#
# Both session flags and chain flags are attributed through this table; the
# rules below covering revision rounds, review loops and chain cost match
# messages that only `evaluate_chain` produces, so a caller that skipped chain
# flags would leave those three rules permanently dead.

_ATTRIBUTION: tuple[tuple[str, str, str], ...] = (
    # (category, substring matched against the flag message, owning block)
    # First match wins, so ORDER IS LOAD-BEARING within a category: the
    # prompt-cache message also contains the word "turns", and must be matched
    # by its own rule before the generic turn-count rule below.
    ("claim_grounding", "verification", "HONESTY_CONSTRAINT"),
    ("claim_grounding", "url", "HONESTY_CONSTRAINT"),
    ("narration", "doesn't describe", "CHAT_APP_CONSTRAINT"),
    ("narration", "short response", "CHAT_APP_CONSTRAINT"),
    ("constraint_violation", "hard-wrapped", "WORKING_CONTEXT"),
    # A promise with nothing armed is WAKE_GUIDANCE failing to land, not a
    # length or formatting problem — matched before the generic rules below.
    ("constraint_violation", "armed no self-wake", "WAKE_GUIDANCE"),
    # Each names the block that asked for the line it is missing. Neither
    # message carries "long answer" or "mobile", but both sit up here with the
    # other owned rules so a later wording change cannot fall through to them.
    ("constraint_violation", "no prior_attempts line", "PLAN_REVIEW_PROMPT"),
    ("constraint_violation", "no 'prior attempts:' line", "CHAIN_CONTEXT"),
    ("constraint_violation", "long answer", "CHAT_APP_CONSTRAINT"),
    ("constraint_violation", "mobile", "MOBILE_HINT"),
    ("efficiency", "prompt-cache", "prompt assembly order (harness)"),
    ("efficiency", "context may be bloated", "context injection (harness)"),
    ("efficiency", "turns", "step prompt scope"),
    ("efficiency", "revision rounds", "PLAN_REVIEW_PROMPT"),
    ("efficiency", "code review looped", "CODE_REVIEW_PROMPT"),
    ("efficiency", "chain cost", "chain budget (harness)"),
    ("test_failure", "", "VERIFY_PROMPT"),
    ("critical_pass", "", "CRITICAL_PASS"),
    ("unoffered_choice", "", "BOT_CONTEXT"),
    ("quiet_question", "", "QUIET_HOURS_BLOCK"),
)


# Categories whose check has been withdrawn. The flags they produced are still
# sitting in `data/evals` -- tens of thousands of them -- and a retired check's
# output must not go on outranking live findings in a digest just because the
# files outlive the code.
#
# Filtered where flags are AGGREGATED for a human, never in `load_evals`: a
# per-instance eval view should still show what was actually recorded at the
# time, and rewriting history on read would make an old session unexplainable.
_RETIRED_CATEGORIES: frozenset[str] = frozenset({"tool_hygiene"})
# The same for one check out of a category that others still use, by how its
# message begins. This one counted characters against a target the prompt no
# longer has.
_RETIRED_MESSAGES: tuple[str, ...] = ("Over-long response",)


def is_retired_flag(category: str, message: str = "") -> bool:
    """True for a flag whose check no longer exists (see `_RETIRED_CATEGORIES`)."""
    return category in _RETIRED_CATEGORIES or (message or "").startswith(_RETIRED_MESSAGES)


def attribute_flag(category: str, message: str) -> str:
    """Name the prompt block or harness area responsible for a flag."""
    msg = (message or "").lower()
    for cat, needle, owner in _ATTRIBUTION:
        if cat == category and (not needle or needle in msg):
            return owner
    return "unattributed"


@dataclass
class DigestRow:
    """One recurring flag, with who owns it.

    ``count`` is the number of SESSIONS the flag appeared in, not the number
    of times it fired. A per-command check fires once per tool call and so can
    fire dozens of times in a single session, which would otherwise bury every
    other finding and make one talkative session look like a systemic problem.
    """
    category: str
    message: str
    count: int
    severity: str
    owner: str
    occurrences: int = 0
    examples: list[str] = field(default_factory=list)


@dataclass
class EvalDigest:
    """Aggregated eval findings over a window."""
    days: int
    sessions: int
    rows: list[DigestRow] = field(default_factory=list)
    median_cache_hit_rate: float | None = None
    resumed_sessions: int = 0
    suppressed_rows: int = 0    # distinct flags below the reporting threshold


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


_LIVE_NUMBER_RE = re.compile(r"\d+(\.\d+)?")


def normalise_flag_message(message: str) -> str:
    """Collapse the live numbers out of a flag message so copies group together.

    Flag text embeds the values that triggered it ("took 22 turns", "took 31
    turns"). Counted verbatim, every occurrence looks unique and nothing ever
    reaches a reporting threshold. Shared with `report.py` so the two commands
    that surface flags can never disagree about how many there were.
    """
    return _LIVE_NUMBER_RE.sub("N", message or "").strip()


def build_digest(
    days: int = 7,
    min_count: int = 3,
    evals: list[SessionEval] | None = None,
) -> EvalDigest:
    """Aggregate recent session evals into a reportable digest.

    Only flags seen in `min_count` or more SESSIONS are reported — a quiet week
    should produce a short message, not a wall of one-offs. The number of
    flags held back is reported so the threshold never hides its own effect.

    `evals` lets a caller that has already loaded the window pass it in rather
    than paying for a second scan of the eval directory.
    """
    if evals is None:
        evals = load_evals(since_hours=days * 24)
    digest = EvalDigest(days=days, sessions=len(evals))
    if not evals:
        return digest

    # Group identical flags on the normalised message.
    grouped: dict[tuple[str, str], dict] = {}
    for ev in evals:
        # A flag counts once per session no matter how often it fired there.
        # Per-command checks fire on every tool call, so raw occurrences would
        # let a single long session outrank a habit spread across fifty.
        seen_here: set[tuple[str, str]] = set()
        for flag in ev.flags:
            # A withdrawn check's flags stay on disk forever; they must not
            # keep outranking live findings here.
            if is_retired_flag(flag.category, flag.message):
                continue
            norm = normalise_flag_message(flag.message)
            key = (flag.category, norm)
            slot = grouped.setdefault(key, {
                "count": 0, "occurrences": 0, "severity": flag.severity,
                "examples": [],
            })
            slot["occurrences"] += 1
            if key not in seen_here:
                seen_here.add(key)
                slot["count"] += 1
                if len(slot["examples"]) < 2:
                    slot["examples"].append(ev.instance_id)
            # Keep the worst severity seen for this flag.
            order = {"info": 0, "warning": 1, "issue": 2}
            if order.get(flag.severity, 0) > order.get(slot["severity"], 0):
                slot["severity"] = flag.severity

    for (category, message), slot in grouped.items():
        if slot["count"] < min_count:
            digest.suppressed_rows += 1
            continue
        digest.rows.append(DigestRow(
            category=category, message=message, count=slot["count"],
            severity=slot["severity"], owner=attribute_flag(category, message),
            occurrences=slot["occurrences"], examples=slot["examples"],
        ))
    digest.rows.sort(key=lambda r: (r.count, r.occurrences), reverse=True)

    # Cache reuse is only meaningful for resumes; fresh spawns have no prefix
    # to hit and would drag the median toward zero for no reason.
    rates = [
        ev.metrics["cache_hit_rate"] for ev in evals
        if ev.metrics.get("resumed_session")
        and isinstance(ev.metrics.get("cache_hit_rate"), (int, float))
    ]
    digest.median_cache_hit_rate = _median([float(r) for r in rates])
    digest.resumed_sessions = len(rates)
    return digest


def load_chain_evals(since_hours: int = 24) -> list[ChainEval]:
    """Load chain evals from the last N hours."""
    return _read_evals("chain-*.json", since_hours, ChainEval.from_dict)
