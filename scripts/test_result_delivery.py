"""Regression test for how a finished answer reaches the thread.

Background: the bot posted a result inline only if it fit under 2000 chars —
one Discord message. Everything bigger collapsed to a card carrying the first
paragraph (<=500 chars) plus an Expand button. Measured against the 643 stored
result files, 568 of them (88%, median 4.4 KB) took that path, so collapsing
was the normal case rather than the exception, and tapping Expand then sliced
the text at 3900 chars anyway. Under all of it sat a silent hard cut at the
Discord embed cap that dropped content with no marker at all.

What this locks down:

  (a) A normal-sized answer arrives WHOLE, chunked across messages, not
      collapsed to a preview.
  (b) A result too big to post inline still gets a card worth reading —
      several paragraphs, and an honest count of what is behind the button.
  (c) Expand yields the FULL text as chunks, and only marks a cut when it
      genuinely ran out of chunks.
  (d) Code fences stay balanced across every split — an odd ``` renders the
      rest of the thread as monospace.
  (e) The last-resort embed cut announces itself and still respects the cap.
  (i) A footer added under a reply that ends inside a code block it never
      closed lands outside that block, on the real send-result path too.
  (j) The same holds for the run-facts line under a summary card, whose
      summary or error can open a code block and never close it.
  (k) What Discord does not draw (tables, marked blocks, deep headings) goes
      out as something it does, once and never inside a code block, and a
      split goes between blocks: a table, a point with what is under it, a
      marked block and a code block stay whole when they fit.

Calls the real production functions so the test can't drift.

Run: python scripts/test_result_delivery.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ROOT)

from bot import config
from bot.claude.types import Instance, InstanceStatus, InstanceType
from bot.discord.formatter import apply_discord_safety, chunk_message, to_discord
from bot.engine import lifecycle
from bot.platform.formatting import (
    _CUT_MARKER_ROOM,
    _leading_preview,
    append_footer,
    format_expanded_result_chunks,
    format_inline_meta_line,
    format_result_md,
)

_failures: list[str] = []


def _check(label: str, cond: bool) -> None:
    if cond:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}")
        _failures.append(label)


def _inst() -> Instance:
    return Instance(
        id="q-999", name=None, instance_type=InstanceType.QUERY,
        prompt="why is it truncating", repo_name="bot", repo_path=_ROOT,
        status=InstanceStatus.COMPLETED,
    )


def _para(n: int, word: str = "word") -> str:
    """A paragraph of roughly n chars, wrapped in short lines."""
    line = " ".join([word] * 12)
    out = []
    while len("\n".join(out)) < n:
        out.append(line)
    return "\n".join(out)


# ---- (a) a normal answer arrives whole ----
print("A normal-sized answer is posted inline, not collapsed")
_check(
    "inline ceiling is well past one Discord message",
    config.RESULT_INLINE_MAX >= 6000,
)
body = _para(4000)
_check("a 4 KB answer is under the inline ceiling", len(body) <= config.RESULT_INLINE_MAX)
chunks = chunk_message(body, limit=2000)
_check("it chunks into several full messages", len(chunks) >= 2)
_check(
    "chunking loses nothing but the newlines it split on",
    "".join(c.replace("\n", "") for c in chunks) == body.replace("\n", ""),
)
_check("every chunk fits a Discord message", all(len(c) <= 2000 for c in chunks))

# ---- (b) the collapse card stands on its own ----
print("A result too big to post inline still gets a readable card")
inst = _inst()
inst.summary = "First paragraph only."
huge = "\n\n".join(_para(900) for _ in range(12))
card = format_result_md(inst, preview=huge)
_check("card carries more than the one-paragraph summary", len(card) > 900)
_check(
    "card honours the preview budget",
    len(card) < config.RESULT_PREVIEW_MAX + 400,
)
_check("card says how much is behind the button", "more characters" in card)
_check("card still shows the instance id", "q-999" in card)

short_body = "Just one short answer."
short_card = format_result_md(inst, preview=short_body)
_check("a short preview is not marked as truncated", "more characters" not in short_card)
_check("no preview falls back to the stored summary", "First paragraph only." in format_result_md(inst))

_prev, dropped = _leading_preview("abc", 1200)
_check("preview under budget drops nothing", dropped == 0 and _prev == "abc")
_prev, dropped = _leading_preview("x " * 2000, 100)
_check("preview over budget reports what it dropped", dropped > 0 and len(_prev) <= 100)

# ---- (c) Expand yields the whole thing ----
print("Expand posts the full result, and only marks a genuine cut")
mid = "\n\n".join(_para(700) for _ in range(6))     # ~4.5 KB — over the old 3900 slice
ex = format_expanded_result_chunks(inst, mid)
_check("a result past the old 3900 slice needs more than one chunk", len(ex) >= 2)
_check("no truncation marker when it all fits", not any("/log q-999" in c for c in ex))
joined = "".join(ex).replace("\n", "")
_check(
    "expanded text contains the whole result",
    joined.endswith(mid.replace("\n", "")[-200:]),
)
_check("first chunk fits an embed", len(ex[0]) <= 4096)
_check("later chunks fit a message", all(len(c) <= 1900 for c in ex[1:]))
_check("first chunk carries the header", "q-999" in ex[0])

giant = "\n\n".join(_para(900) for _ in range(60))   # ~55 KB
ex2 = format_expanded_result_chunks(inst, giant, max_chunks=3)
_check("a giant result is capped at max_chunks", len(ex2) == 3)
_check("the cap is announced with a count", "more characters" in ex2[-1])
_check("the cap points at /log", "/log q-999" in ex2[-1])

# ---- (d) fences stay balanced ----
print("Code fences survive every split")
fenced = "intro\n\n```python\n" + _para(5000, "code") + "\n```\n\nafter"
exf = format_expanded_result_chunks(inst, fenced)
_check("expand keeps fences balanced", all(c.count("```") % 2 == 0 for c in exf))
_check("chunk_message keeps fences balanced", all(
    c.count("```") % 2 == 0 for c in chunk_message(fenced, limit=2000)
))
_check(
    "safety pass keeps fences balanced",
    apply_discord_safety(fenced, 4096).count("```") % 2 == 0,
)

# ---- (e) the last-resort cut is visible ----
print("The embed cap cut announces itself")
over = "z" * 9000
safe = apply_discord_safety(over, 4096)
_check("still respects the embed cap", len(safe) <= 4096)
_check("marks that it cut", "cut:" in safe)
_check("names how much it dropped", "more chars" in safe and "/log" in safe)
_check("text under the cap is untouched", apply_discord_safety("hello", 4096) == "hello")
_check(
    "content limit is respected too",
    len(apply_discord_safety(over, 2000)) <= 2000,
)

# ---- (f) the cut marker fits inside the budget it was sized for ----
print("The 'more characters' marker is paid for, not bolted on")
_check("marker room is reserved", _CUT_MARKER_ROOM >= 64)
capped = format_expanded_result_chunks(inst, giant, max_chunks=4)
_check("marked last chunk still fits a Discord message", len(capped[-1]) <= 2000)
one = format_expanded_result_chunks(inst, giant, first_budget=3900, max_chunks=1)
_check("single-chunk expand still fits an embed", len(one[0]) <= 4096)
_check("single-chunk expand is marked", "more characters" in one[0])
_check(
    "max_chunks below 1 is clamped, not an empty list",
    len(format_expanded_result_chunks(inst, mid, max_chunks=0)) == 1,
)

# ---- (g) an unbalanced fence never reaches the card ----
print("A preview that lands mid-code-block closes it")
fenced_head = "```python\n" + _para(4000, "x") + "\n```\n\ntail"
card_f = format_result_md(inst, preview=fenced_head)
_check("preview card has balanced fences", card_f.count("```") % 2 == 0)
_check(
    "the 'more characters' line is outside the code block",
    card_f.rfind("```") < card_f.find("more characters"),
)

# ---- (h) inline delivery keeps the run facts ----
print("An inline result still reports duration, tokens and cost")
inst.duration_ms = 92000
inst.input_tokens = 4000
inst.output_tokens = 130
inst.cost_usd = 0.0421
line = format_inline_meta_line(inst, "opus · worktree: claude-bot/t-1")
_check("meta line is one grey line", line.startswith("-# ") and "\n" not in line)
_check("carries duration", "1.5m" in line)
_check("carries tokens", "4.1k" in line)
_check("carries cost", "$0.0421" in line)
_check("carries where it ran", "worktree: claude-bot/t-1" in line)
_check("stays short enough to ignore", len(line) < 120)

blank = Instance(
    id="q-1", name=None, instance_type=InstanceType.QUERY, prompt="p",
    repo_name="bot", repo_path=_ROOT, status=InstanceStatus.COMPLETED,
)
_check(
    "a run with no numbers yet still produces a valid line",
    format_inline_meta_line(blank, "").startswith("-# "),
)

# ---- (i) a footer never lands inside a trailing open fence ----
print("A footer under a reply that ends mid-fence stays outside the block")
meta = "-# 1.5m \u00b7 4.1k \u00b7 $0.0421 \u00b7 Build \u00b7 master"
open_tail = "Here is the fix:\n\n```python\nprint('hi')\n"
out = append_footer(open_tail, meta)
_check("closes the open fence before the footer", out.count("```") % 2 == 0)
_check("footer comes after the last fence", out.rfind("```") < out.find(meta))
_check("footer is the last line", out.endswith("\n" + meta))
closed = "Done.\n\n```\nok\n```"
_check(
    "a balanced reply is unchanged apart from the footer",
    append_footer(closed, meta) == closed + "\n" + meta,
)
_check(
    "plain text gets the footer on its own line",
    append_footer("hello", meta) == "hello\n" + meta,
)

long_open = "intro\n\n```python\n" + _para(5000, "code")
pieces = chunk_message(append_footer(long_open, meta), limit=2000)
_check("long open-fence reply: every chunk balanced",
       all(c.count("```") % 2 == 0 for c in pieces))
_check("long open-fence reply: footer outside the fence in the last chunk",
       meta in pieces[-1]
       and pieces[-1][:pieces[-1].find(meta)].count("```") % 2 == 0)

exp_open = "```python\n" + _para(20000, "x")
exp = format_expanded_result_chunks(inst, exp_open, max_chunks=2)
_check("expand cut marker sits outside the fence",
       exp[-1].rfind("```") < exp[-1].find("more characters"))
_check("expand cut marker keeps its blank line", "\n\n-# +" in exp[-1])


class _Messenger:
    def __init__(self) -> None:
        self.posts: list[str] = []

    def markdown_to_markup(self, text: str) -> str:
        return text

    def chunk_message(self, text: str) -> list[str]:
        return chunk_message(text, limit=2000)

    def format_mention(self, uid: str) -> str:
        return f"<@{uid}>"

    async def send_result(self, channel_id, markup, **kw):  # noqa: ANN001, ANN003
        self.posts.append(markup)
        return f"m{len(self.posts)}"

    async def send_text(self, channel_id, text, *a, **kw):  # noqa: ANN001, ANN002, ANN003
        self.posts.append(text)
        return f"m{len(self.posts)}"


class _Store:
    def get_autopilot_chain(self, _sid):  # noqa: ANN001
        return None

    def update_instance(self, inst, critical: bool = False, wait: bool = False) -> None:  # noqa: ANN001
        pass


live = Instance(
    id="q-998", name=None, instance_type=InstanceType.QUERY, prompt="p",
    repo_name="bot", repo_path=tempfile.gettempdir(),
    status=InstanceStatus.COMPLETED, mode="build",
)
live.duration_ms = 92000
live.cost_usd = 0.0421
ctx = SimpleNamespace(
    source="user", store=_Store(), messenger=_Messenger(),
    platform="discord", user_id=None, channel_id="c1",
)
reply = "Run this:\n\n```bash\nls -la\n"
asyncio.run(lifecycle.send_result(ctx, live, reply))
posted = "\n".join(ctx.messenger.posts)
_check("send_result took the inline path", len(ctx.messenger.posts) == 1
       and "Run this:" in posted)
_check("send_result: posted text has balanced fences",
       posted.count("```") % 2 == 0)
# Even count of fences before the footer = the footer is outside any block.
_check("send_result: the run-facts line is outside the code block",
       "$0.0421" in posted
       and posted[:posted.find("$0.0421")].count("```") % 2 == 0)

# ---- (j) the summary card's run facts stay outside an open fence ----
print("The summary card's run-facts line stays outside an open fence")


def _meta_outside(card: str) -> bool:
    head, _, last = card.rpartition("\n")
    return head.count("```") % 2 == 0 and "```" not in last and "Build" in last


card_inst = Instance(
    id="t-997", name=None, instance_type=InstanceType.TASK, prompt="p",
    repo_name="bot", repo_path=tempfile.gettempdir(),
    status=InstanceStatus.COMPLETED, mode="build",
)
card_inst.duration_ms = 92000
card_inst.summary = "Fixed it: ```python x = 1"
_check("summary ending mid-fence: run facts outside the block",
       _meta_outside(format_result_md(card_inst)))
card_inst.status = InstanceStatus.FAILED
card_inst.error = "Traceback:\n```\nKeyError: 'x'"
_check("error ending mid-fence: run facts outside the block",
       _meta_outside(format_result_md(card_inst)))
card_inst.status = InstanceStatus.COMPLETED
card_inst.summary = "All good."
_check("a plain summary card is unchanged in shape",
       format_result_md(card_inst).count("```") == 0
       and format_result_md(card_inst).startswith("**"))

# ---- (k) written for the app, readable in Discord ----
print("What Discord does not draw, and where an answer is split")
WIDE = ("| Way | Cost | When |\n|---|---|---|\n"
        "| **By train**, with one change on the way | 24 euro, or 19 a day before | every half hour until eleven |\n"
        "| By car | 31 euro | whenever |")
SMALL = "| a | b |\n|---|---|\n| 1 | x \\| y |"
LIST = "- first\n  - inside the first\n    - and inside that\n- second\n\n  still the second"
CODE = "```python\n# | a | b |\n#### not a heading\n> [!NOTE] nor a block\n```"
MARKED = {
    "NOTE": "Result", "TIP": "Result", "WARNING": "Watch out", "caution": "Watch out",
    "IMPORTANT": "For you to decide",
}
wide = to_discord(WIDE)
_check("a wide table becomes points", wide.startswith("- **By train, with one change on the way**: 24 euro, or 19 a day before; every"))
_check("without a dash in it", "\u2014" not in wide)
_check("a small one a code block, and a pipe in a cell stays", to_discord(SMALL).startswith("```\na") and "x | y" in to_discord(SMALL))
_check("every marked block starts with its word", all(
    to_discord(f"> [!{name}]\n> It is so.") == f"> **{word}**\n> It is so." for name, word in MARKED.items()))
_check("also with the text on the same line", to_discord("> [!NOTE] It is so.") == "> **Result**\n> It is so.")
_check("another word stays what it was", to_discord("> [!BUG]\n> x") == "> [!BUG]\n> x")
_check("an ordinary quote too", to_discord("> said\n> so") == "> said\n> so")
_check("a deep heading is a bold line", to_discord("#### Deep **one** ##\n##### x") == "**Deep one**\n**x**")
_check("a heading Discord draws stays", to_discord("### Three\n|") == "### Three\n|")
_check("a list inside a list stays", to_discord(LIST + "\n>") .startswith(LIST))
_check("nothing changes inside a code block", to_discord(CODE) == CODE and to_discord("~~~\n> [!NOTE]\n~~~") == "~~~\n> [!NOTE]\n~~~")
_check("nor in one that never closes", to_discord(CODE[:-4]) == CODE[:-4])
_check("a table in a marked block is drawn as well",
       to_discord("> [!NOTE]\n" + "\n".join(f"> {line}" for line in SMALL.split("\n"))).startswith("> **Result**\n> ```\n> a"))

parts = [_para(700), "## Which way", WIDE, _para(500), LIST, *(f"> [!{n}]\n> {'word ' * 120}so." for n in MARKED), CODE, SMALL, _para(700)]
whole = "\n\n".join(parts)
drawn = to_discord(whole)
_check("done twice is done once", to_discord(drawn) == drawn)
out = chunk_message(drawn, 2000)
_check("it takes several messages", len(out) >= 3 and all(len(c) <= 2000 for c in out))
_check("no block is cut that fits in one", all(any(to_discord(p) in c for c in out) for p in parts))
_check("a heading goes with what is under it", any(f"## Which way\n\n{wide}" in c for c in out))
_check("nothing is lost", "".join("".join(out).split()) == "".join(drawn.split()))
_check("the safety pass leaves the pieces alone", [apply_discord_safety(c, 2000) for c in out] == out)

long_code = chunk_message("Look:\n\n```json\n" + '{"a": 1}\n' * 500 + "```\n\nDone.", 2000)
_check("a cut code block keeps its language", all(c.startswith("```json\n") for c in long_code[1:-1]) and len(long_code) >= 3)
_check("and starts right away, no empty message in front", len(long_code[0]) > 1000)
long_quote = chunk_message("> [!NOTE]\n" + f"> {'word ' * 30}\n" * 30, 2000)
_check("a cut quote stays a quote", len(long_quote) >= 3 and all(line.startswith(">") for c in long_quote for line in c.strip().split("\n")))
long_table = chunk_message("| a | b |\n|---|---|\n" + "| 1 | 2 |\n" * 400, 2000)
_check("a cut table repeats its first row", all(c.startswith("| a | b |\n|---|---|\n") for c in long_table))
_prev, dropped = _leading_preview(f"{_para(600)}\n\n{WIDE}\n\n{_para(3000)}", 700)
_check("the short card stops before a table too", _prev == _para(600) and dropped > 3000)
exk = format_expanded_result_chunks(inst, whole, first_budget=1900, rest_budget=1900)
_check("and Expand cuts by the same rule", len(exk) >= 3 and all(any(p in c for c in exk) for p in parts))

print()
if _failures:
    print(f"{len(_failures)} FAILURE(S):")
    for f in _failures:
        print(f"  - {f}")
    sys.exit(1)
print("All checks passed.")
