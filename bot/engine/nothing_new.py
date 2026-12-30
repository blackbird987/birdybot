"""A check that found nothing new is not news.

A wake, a watch or a nudge resumes a session with nobody waiting for it. Often it
looks, finds nothing, and says so. Such a run used to put its session back at the
top of the list, over what the owner still had to answer there.

The run says it itself, with ``[NOTHING_NEW]`` on a line of its own at the end, or by
saying nothing at all next to ``[TURN_COMPLETE]``. The verdict is given once, in
``lifecycle.finalize_run``, and kept on the run (``Instance.nothing_new``): every
list, tag and reader skips a run that has it, so they all still see the last run
that did have news. Never read from what the text means. In doubt it is news.

Design note: ``docs/design/watches.md`` ("Nothing new is not news").
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from bot import config
from bot.claude.types import InstanceOrigin, InstanceStatus
from bot.platform.formatting import collapse_bot_directives, strip_verify_blocks
from bot.store import event_log
from bot.textutil import is_quoted_example, mask_tilde_bodies

if TYPE_CHECKING:
    from bot.claude.types import Instance, RunResult
    from bot.platform.base import RequestContext

log = logging.getLogger(__name__)

EVENT = "nothing_new"
_MARK_RE = re.compile(r"(?m)^[ \t]*" + re.escape(config.NOTHING_NEW_SENTINEL) + r"[ \t]*$")
_DIRECTIVE_RE = re.compile(r"\[BOT_CMD:\s*/(\w+)[^\]]*\]")
_FENCE_RE = re.compile(r"(?m)^[ \t]*~~~\w*[ \t]*$")
_MAY_FOLLOW = frozenset({"wake", "watch"})
# At the end of a word, so not the one inside an address.
_QUESTION_RE = re.compile(r"\?(?=[\s\"'”’)\]*_~`|]|$)")
_NEEDS_OWNER_RE = re.compile(r"needs\s*=\s*[\"']?you", re.IGNORECASE)
_TRIES = 10


def _directives(scan: str) -> list[re.Match]:
    return [m for m in _DIRECTIVE_RE.finditer(scan) if not is_quoted_example(scan, m.start())]


def has_mark(text: str | None) -> bool:
    """Whether the text ends with the mark. Only a new wake or watch may follow."""
    scan = mask_tilde_bodies(text or "")
    marks = [m for m in _MARK_RE.finditer(scan) if not is_quoted_example(scan, m.start())]
    if not marks:
        return False
    rest = scan[marks[-1].end():]
    if any(m.group(1) not in _MAY_FOLLOW for m in _DIRECTIVE_RE.finditer(rest)):
        return False
    return not _FENCE_RE.sub("", _DIRECTIVE_RE.sub("", rest)).strip()


def _says_nothing(text: str) -> bool:
    """The silent turn: ``[TURN_COMPLETE]`` and not a word next to it."""
    return (config.TURN_COMPLETE_SENTINEL in text
            and not collapse_bot_directives(strip_verify_blocks(text)).strip())


def _asks_for_something(text: str) -> bool:
    scan = mask_tilde_bodies(text)
    found = _directives(scan)
    return (any(m.group(1) not in _MAY_FOLLOW or _NEEDS_OWNER_RE.search(m.group(0)) for m in found)
            or bool(_QUESTION_RE.search(scan)))


def may_be(inst: Instance) -> bool:
    """Whether this run can turn out to be one at all, known before it starts.

    Not what the owner started early or retried by hand, not the first turn of a
    spawned child, and not a parent that hears from its children: those are waited for.
    """
    return bool(inst.woken and inst.unattended and inst.origin == InstanceOrigin.DIRECT)


def verdict(inst: Instance, result: RunResult) -> bool:
    """Whether this finished run found nothing new. Its status is known by now."""
    text = result.result_text or ""
    return bool(
        may_be(inst)
        and inst.status == InstanceStatus.COMPLETED
        and not (result.is_error or result.interrupted or result.needs_input
                 or result.session_recovery_exhausted)
        and not (inst.error or inst.cut_off or inst.needs_input or inst.decided_away)
        and (has_mark(text) or _says_nothing(text))
        and not _asks_for_something(text))


def _tries_before(store, inst: Instance) -> list[Instance]:  # noqa: ANN001
    """The runs this one did again or carried on: a usage limit or a restart of the
    bot ended them. Together they are one check."""
    found: list[Instance] = []
    while len(found) < _TRIES:
        if inst.continues:
            old = store.get_instance(inst.continues)
        else:
            old = store.get_instance(inst.parent_id) if inst.parent_id else None
            if old is not None and old.status != InstanceStatus.FAILED:
                old = None
        if old is None or not may_be(old) or old in found:
            break
        found.append(old)
        inst = old
    return found


def decide(ctx: RequestContext, inst: Instance, result: RunResult) -> list[str]:
    """Give the verdict and write it on the run, and on the tries before it.

    Returns the ids of the runs it is about, none when it is news. The caller saves
    ``inst`` itself.
    """
    try:
        inst.nothing_new, ctx.quiet_run = verdict(inst, result), None
        if not inst.nothing_new:
            return []
        tries = _tries_before(ctx.store, inst)
        for old in tries:
            old.nothing_new = True
            ctx.store.update_instance(old)
        ctx.quiet_run = inst.id
        ids = [inst.id, *(t.id for t in tries)]
        log.info("%s found nothing new (runs %s)", inst.id, ", ".join(ids))
        # So a reader of the log can leave out what these runs put in the thread.
        event_log.record(EVENT, ctx.channel_id, instance_id=inst.id, data={"runs": ids})
        return ids
    except Exception:
        log.exception("No verdict on %s, so it is news", inst.id)
        inst.nothing_new, ctx.quiet_run = False, None
        return []


def newest_with_news(runs):  # noqa: ANN001, ANN201
    """The first of these that had news, newest first. All quiet: the newest one."""
    runs = list(runs)
    return next((r for r in runs if not r.nothing_new), runs[0] if runs else None)
