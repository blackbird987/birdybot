"""Handing over a page: the ``[BOT_CMD: /page]`` directive.

A session made one HTML file and wants the owner to open it in the own app. This
reads the file, takes the keys out, keeps a copy and says in the thread that it is
there. Dispatched with ``/image`` and like it: after the turn, before the card of
the answer. How the page is opened, and what holds it in, is ``bot/app_server/pages.py``.
Design note: ``docs/design/app-server.md``, "A page a session made".

Rules that must hold:

- The file is read once, through ``open_contained``, and those bytes are what is
  judged, filtered and kept. Nobody looks at its name again.
- Kept first, then said. A page nobody kept was not delivered, and a page nobody
  was told about is not kept.
- The bot never opens a page or shows what is in one, and nothing in it gets into a
  prompt. What the session hears about its page names a place and never a value.
- Scripts only for a session of the owner that nothing holds in.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from bot.claude.sandbox import instance_confined
from bot.engine.images import (
    ARRIVED_NOTE, Kind, Trouble, allowed_roots, resolve_file, resolve_image, share_directives, tell_troubles,
    too_large,
)
from bot.engine.waiting import one_line
from bot.fsutil import open_contained
from bot.pictures import kind_of
from bot.platform.base import PageSpec
from bot.platform.recording import went_out
from bot.store import event_log, file_store
from bot.textutil import DIRECTIVE_ARGS

if TYPE_CHECKING:
    from bot.claude.types import Instance
    from bot.platform.base import RequestContext

log = logging.getLogger(__name__)

PAGE = Kind("page", frozenset({".html"}), 5_000_000, "not an .html file")
MAX_PAGES_PER_RESPONSE = 3
TITLE_CHARS = 100

_PAGE_DIRECTIVE_RE = re.compile(rf"(?m)^[ \t]*\[BOT_CMD:\s*/page\b({DIRECTIVE_ARGS}*)\][ \t]*$")

# What a page would get from somewhere else, where it can't get anything. A cheap
# look to help whoever made it, and no wall: an ordinary link does not count, and
# neither does what a script still has to fill in. Every repeat has an end, because
# a pattern that searches holds up the whole bot, and a page can be anything.
_FROM = r"""\s{0,9}["']?+\s{0,9}+(?!(?:data:|blob:|about:|[\#$+{"'>)]|\.{3}|$))\S"""
_ELSEWHERE = (
    ("a `src`", re.compile(rf"<[a-z][^<>]{{0,2000}}?\ssrc\s{{0,9}}={_FROM}", re.I)),
    ("a `<link>`", re.compile(rf"<link\b[^<>]{{0,2000}}?\shref\s{{0,9}}={_FROM}", re.I)),
    ("a `url()` in its style", re.compile(rf"(?<![\w.])url\({_FROM}")),
    ("an `@import`", re.compile(r"""@import\s{1,9}(?:url\(|["'])""")),
)


def parse_page_directives(text: str) -> list[tuple[str, dict[str, str]]]:
    """The path, and every key there is, of each page a turn hands over."""
    return share_directives(text, _PAGE_DIRECTIVE_RE)


async def deliver_pages(ctx: RequestContext, result_text: str, inst: Instance) -> list[Trouble]:
    """Hand over every page in ``result_text``, and say what the session has to
    hear about them. Never raises: the answer itself still has to go out."""
    troubles: list[Trouble] = []
    try:
        asked = parse_page_directives(result_text)
        for at, (raw, kv) in enumerate(asked):
            if at >= MAX_PAGES_PER_RESPONSE:
                troubles.append(Trouble(
                    raw, f"over the {MAX_PAGES_PER_RESPONSE}-pages-per-reply limit, not sent", PAGE.what))
                continue
            try:
                troubles += await _deliver(ctx, raw, kv, inst)
            except Exception as exc:
                log.exception("/page: not delivered")
                troubles.append(Trouble(raw, f"it could not be posted ({type(exc).__name__})", PAGE.what))
    except Exception:
        log.exception("/page: directive parsing failed")
    await tell_troubles(ctx, troubles)
    # A turn that answers such a note hears no more about it, or it would go on.
    if ARRIVED_NOTE in (getattr(inst, "prompt", None) or ""):
        troubles = [t for t in troubles if not t.arrived]
    return troubles


async def _deliver(ctx: RequestContext, raw: str, kv: dict[str, str], inst: Instance) -> list[Trouble]:
    confined = instance_confined(ctx.store, inst, ctx=ctx)
    try:
        path, html = await asyncio.to_thread(_read, raw, inst, confined)
    except _Refused as exc:
        log.warning("/page refused: %s", exc)
        return [Trouble(raw, str(exc), PAGE.what)]
    # The page is in the event log and its store and nowhere else.
    if not event_log.active() or event_log.is_covered():
        return [Trouble(raw, "the bot is not recording conversations now, and a page has no other place", PAGE.what)]

    different: list[str] = []
    picture = None
    if wanted := kv.get("picture", "").strip():
        picture, why = await asyncio.to_thread(_picture, wanted, inst, confined)
        if picture is None:
            different.append(f"its picture `{wanted}` is not with it: {why}")

    kept = await file_store.keep_page(html)
    if kept is None:
        return [Trouble(raw, "the bot could not keep a copy of it", PAGE.what)]
    try:
        posted = await ctx.messenger.send_page(ctx.channel_id, PageSpec(
            title=one_line(kv.get("title") or path.stem, TITLE_CHARS) or PAGE.what,
            name=path.name, size=len(html), copy=kept, scripts=not confined,
            picture_path=str(picture) if picture else None))
    except BaseException:
        await file_store.drop(kept)
        raise
    if not went_out(posted):
        await file_store.drop(kept)
        return [Trouble(raw, "Discord posted nothing", PAGE.what)]
    log.info("/page: delivered one page to %s", ctx.channel_id)
    if kept.hid:
        different.append("the filter for keys hid something in it, and a part may not work because of that "
                         "(a word such as `secret` or `token` with a value behind it can read like a key)")
    if found := await asyncio.to_thread(loads_from_elsewhere, html):
        different.append(f"it loads something from outside itself ({', '.join(found)}), and that stays empty: "
                         "everything has to be in the one file, pictures as `data:`")
    return [Trouble(raw, what, PAGE.what, arrived=True) for what in different]


class _Refused(Exception):
    """Why a file is no page to hand over, in words for the session."""


def _read(raw: str, inst: Instance, confined: bool) -> tuple[Path, bytes]:
    path, reason = resolve_file(raw, inst, PAGE, sandboxed=confined)
    if path is None:
        raise _Refused(reason)
    opened = next((f for root in allowed_roots(inst, confined) if (f := open_contained(path, root))), None)
    if opened is None:
        raise _Refused("file not readable")
    with opened:
        html = opened.read(PAGE.max_bytes + 1)
    if len(html) > PAGE.max_bytes:
        raise _Refused(too_large(len(html), PAGE))
    if not html.strip():
        raise _Refused("file is empty")
    if kind_of(html[:64]):
        raise _Refused("it is a picture and not a page, share that with /image")
    try:
        html.decode("utf-8")
    except UnicodeDecodeError:
        raise _Refused("it is not text in UTF-8") from None
    if b"\0" in html:
        raise _Refused("it is not text in UTF-8")
    return path, html


def _picture(raw: str, inst: Instance, confined: bool) -> tuple[Path | None, str]:
    path, reason = resolve_image(raw, inst, sandboxed=confined)
    if path is None:
        return None, reason
    try:
        with open(path, "rb") as file:
            known = kind_of(file.read(64))
    except OSError:
        return None, "file not readable"
    return (path, "") if known else (None, "it is no picture, whatever its name says")


def loads_from_elsewhere(html: bytes) -> list[str]:
    """What in the page asks for something outside it, as places and not as values."""
    text = html.decode("utf-8", errors="replace")
    return [place for place, pattern in _ELSEWHERE if pattern.search(text)]
