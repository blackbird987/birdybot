#!/usr/bin/env python3
"""The suggested reply: the /suggest directive, and when it is gone.

A session may put its owner's most likely next message in the empty field of the own
app. Pinned here, from docs/design/suggested-reply.md:

  * only the directive offers one, read past what stands in a tilde block, and what
    would be a command, a second directive, a repo command, a secret or more than one
    short line is left out with the reason in the log;
  * choices win, and nothing is offered while a chain runs;
  * it shows nowhere but the field: not in Discord, a summary, a parent's excerpt or
    the log of what was said;
  * the start of any later turn takes it away, whoever starts it, and only a run
    that is no turn, or a check that found nothing new, leaves it;
  * a state file that is older than what happened never brings one back.

What the app sends back is pinned in scripts/test_app_inbox.py.

    python scripts/test_suggest.py            # all
    python scripts/test_suggest.py restart    # those with "restart" in the name
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import json
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import World, check, run_cases  # noqa: E402
from test_nothing_new import MARK, QUIET, T, model, start, wake  # noqa: E402

from bot import config  # noqa: E402
from bot.app_server.events import Page  # noqa: E402
from bot.claude import parser  # noqa: E402
from bot.claude.types import InstanceOrigin  # noqa: E402
from bot.discord import orchestrator  # noqa: E402
from bot.engine import lifecycle  # noqa: E402
from bot.engine.directives import suggest  # noqa: E402
from bot.platform.formatting import collapse_bot_directives  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

GO = "Go, and leave the old button in"
CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


def reply(*lines: str, args: str = "", extra: str = "") -> str:
    body = "\n".join(lines)
    return f"It is ready to build.\n\n[BOT_CMD: /suggest{args}]\n~~~suggest\n{body}\n~~~\n{extra}"


OFFER = [["say", reply(GO)]]


def offered(w: World) -> dict | None:
    return suggest.current(w.store, T)


# --- The directive ------------------------------------------------------------

@case
async def the_directive_is_read(_w: World) -> None:
    for said in (GO, "Go", "yes", "Look at `state.json` first, then go"):
        check(f"{said!r} is offered", suggest.parse(reply(said)).text == said, suggest.parse(reply(said)))
    check("empty lines and spaces go", suggest.parse(reply("", f"  {GO}  ", "")).text == GO)
    check("nothing asked, nothing offered", suggest.parse("I suggest you go.") == suggest.Parsed())
    check("just as long as it may be", suggest.parse(reply("go on " * 15)).text == ("go on " * 15).strip())

    left_out = {
        "longer than 90 characters": reply("a" * 91),
        "starts like a command": reply("/merge q-1"),
        "contains directive syntax": reply("Go [BOT_CMD: /chain]"),
        "more than one line": reply("Go", "and more"),
        "no body": "Ready.\n\n[BOT_CMD: /suggest]\n",
        "arguments": reply("Go", args=" now=1"),
        "more than one": reply("Go") + reply("No"),
        "reads like a repo command": reply("create repo shiny"),
        "the reply offers choices": reply("Go", extra="\n[BOT_CMD: /choices]\n~~~choices\nA\nB\n~~~\n"),
        "reply hands off to /chain or /spawn": reply("Go", extra="\n[BOT_CMD: /chain]\n~~~plan\nx\n~~~\n"),
        "has something secret in it": reply("Use ghp_" + "a1B2" * 9),
    }
    for why, text in left_out.items():
        check(f"left out: {why}", suggest.parse(text) == suggest.Parsed(refused=why), suggest.parse(text))
    check("not next to /spawn either", suggest.parse(
        reply("Go", extra="\n[BOT_CMD: /spawn repo=a title=\"b\"]\n~~~spawn\nx\n~~~\n")).text is None)
    check("not while a chain runs", suggest.parse(reply("Go"), chain_active=True).refused == "chain running")
    for shown in (f"~~~plan\n{reply('Go')}~~~", f"```\n{reply('Go')}```", "Write `[BOT_CMD: /suggest]` for it."):
        check("one that is only shown offers nothing", suggest.parse(shown) == suggest.Parsed(), shown)


@case
async def it_shows_nowhere_else(_w: World) -> None:
    text = reply(GO)
    check("no trace in the text", collapse_bot_directives(text).strip() == "It is ready to build.",
          collapse_bot_directives(text))
    check("none in the summary", parser.extract_summary(text) == "It is ready to build.", parser.extract_summary(text))
    child = types.SimpleNamespace(inst=types.SimpleNamespace(read_result_text=lambda: text, summary=None))
    check("none in what a parent reads first", "uggest" not in orchestrator._excerpt_of(child)
          and GO not in orchestrator._excerpt_of(child))
    check("and an answer that is nothing else has no words", collapse_bot_directives(
        f"[BOT_CMD: /suggest]\n~~~suggest\n{GO}\n~~~").strip() == "")


@case
async def the_prompt_and_the_code_agree(_w: World) -> None:
    check("the length it is told is the length it gets", f"{suggest.MAX_CHARS} characters" in config.BOT_CONTEXT)
    said = config.BOT_CONTEXT.split("[BOT_CMD: /suggest]")[1].split("~~~suggest")[1].split("~~~")[0]
    check("its example is one that is offered", suggest.parse(reply(said.strip())).text == said.strip(), said)


@case
async def it_is_kept_like_the_rest(_w: World) -> None:
    path = Path(tempfile.mkdtemp()) / "state.json"
    entry = {"id": "s", "text": GO, "run": "q-1", "at": time.time()}
    store = StateStore(path, path.parent / "results")
    store.put_suggestion(T, entry)
    store.save(wait=True)
    store.list_suggestions().clear()
    check("what is listed is a copy", store.list_suggestions() == {T: entry})
    check("it comes back from the file", StateStore(path, path.parent / "results").list_suggestions() == {T: entry})
    check("a run that is not there offers nothing", suggest.offered(store) == {})
    store.pop_suggestion(T)
    check("gone", store.list_suggestions() == {})
    for wrong in ({}, {"id": "s"}, {**entry, "at": "now"}, "text", None):
        store.put_suggestion(T, wrong)
        check("a wrong one is no error and offers nothing", suggest.offered(store) == {}, wrong)


# --- When it is there, and when it is gone ------------------------------------

@case
async def an_answer_offers_one(w: World) -> None:
    first = await start(w, *OFFER)
    now = offered(w) or {}
    check("it stands", now.get("text") == GO and now.get("run") == first.id, now)
    shown = "\n".join(w.messenger.shown.values())
    check("Discord knows nothing of it", GO not in shown and "uggest" not in shown, shown)
    check("nor does the summary", GO not in (first.summary or ""), first.summary)
    m = model(w)
    page = m.thread(T, Page([], 0, False, False, 0))
    check("the app gets it with the thread", page["suggested"] == {"id": now["id"], "text": GO}, page["suggested"])
    check("and in no list", GO not in json.dumps([m.home(), page["thread"], page["item"]], default=str))
    rows = w.store.list_suggestions()
    check("one per thread", list(rows) == [T], rows)


@case
async def a_message_takes_it_away(w: World) -> None:
    await start(w, *OFFER)
    w.cli([["gate"], ["say", "On it."]])
    w.say(T, "Something else first.")
    await w.hanging()
    check("already while it works", offered(w) is None and not w.store.list_suggestions())
    w.open_gate()
    await w.idle()
    check("and after", offered(w) is None)


@case
async def the_next_answer_brings_its_own(w: World) -> None:
    await start(w, *OFFER)
    old = offered(w)
    w.cli([["say", reply("Merge it")]])
    w.say(T, "ok")
    await w.idle()
    new = offered(w) or {}
    check("the new one stands", new.get("text") == "Merge it" and new["id"] != old["id"], new)


@case
async def a_wake_with_news_takes_it_away(w: World) -> None:
    await start(w, *OFFER)
    await wake(w, [["say", f"Build 7 is done.\n{config.TURN_COMPLETE_SENTINEL}"]])
    check("gone", offered(w) is None, offered(w))


@case
async def a_quiet_check_leaves_it(w: World) -> None:
    await start(w, *OFFER)
    was = offered(w)
    got = await wake(w, QUIET)
    check("the check was quiet", got.nothing_new)
    check("it stands as it was", offered(w) == was and was is not None, offered(w))
    got = await wake(w, [["say", f"{reply('Look again')}\n{MARK}"]])
    check("one that suggests something is news", not got.nothing_new and offered(w)["text"] == "Look again")


@case
async def the_short_version_leaves_it(w: World) -> None:
    first = await start(w, *OFFER)
    was = offered(w)
    w.cli([["say", reply("Do something else")]])
    w.tap(T, "tldr", first.id)
    await w.idle()
    check("the short version ran", w.runs()[-1].origin == InstanceOrigin.TLDR, w.runs()[-1].origin)
    check("it stands, and the short version offers none", offered(w) == was and was is not None, offered(w))


@case
async def a_retry_takes_it_away(w: World) -> None:
    first = await start(w, *OFFER)
    w.cli([["say", "Once more."]])
    w.tap(T, "retry", first.id)
    await w.idle()
    check("a second run", len(w.runs()) == 2)
    check("gone", offered(w) is None, offered(w))


@case
async def a_chain_takes_it_away(w: World) -> None:
    first = await start(w, *OFFER)
    w.cli([["gate"], ["say", reply("Ship it")]])
    w.tap(T, "review_plan", first.id)
    await w.hanging()
    check("gone when a step starts", not w.store.list_suggestions(), w.store.list_suggestions())
    w.open_gate()
    await w.idle()
    check("a step offers none of its own", offered(w) is None, offered(w))


@case
async def a_turn_cut_off_by_a_restart_took_it_away(w: World) -> None:
    await start(w, *OFFER)
    w.cli([["hang"]], [["say", "Done after all."]])
    w.say(T, "Go on.")
    await w.hanging()
    await w.stop()
    w.boot()
    check("gone after the restart", offered(w) is None, offered(w))
    await w.idle()
    check("and stays gone", offered(w) is None, offered(w))


@case
async def a_restart_keeps_one_that_stands(w: World) -> None:
    await start(w, *OFFER)
    was = offered(w)
    await w.stop()
    w.boot()
    await w.idle()
    check("it stands", was is not None and offered(w) == was, offered(w))


@case
async def an_older_file_brings_none_back(w: World) -> None:
    await start(w, *OFFER)
    stale = w.store.list_suggestions()[T]
    w.cli([["say", "Went on."]])
    w.say(T, "Go on.")
    await w.idle()
    w.store.put_suggestion(T, stale)   # an older version of the bot never retires one
    check("its answer is not the last one", offered(w) is None, offered(w))
    w.store.put_suggestion(T, {**stale, "run": w.runs()[-1].id, "at": time.time() - suggest.TTL_SECONDS - 1})
    check("nor is one of more than a week ago", offered(w) is None, offered(w))


@case
async def the_app_sees_none_while_something_goes_on(w: World) -> None:
    await start(w, *OFFER)
    entry = w.store.list_suggestions()[T]
    w.cli([["gate"], ["say", "On it."]])
    w.say(T, "Something else first.")
    await w.hanging()
    w.store.put_suggestion(T, {**entry, "run": w.runs()[-1].id})
    page = model(w).thread(T, Page([], 0, False, False, 0))
    check("not while it works", page["suggested"] is None, page["suggested"])
    w.open_gate()
    await w.idle()


@case
async def what_starts_no_answer_offers_none(_w: World) -> None:
    check("runs without directives are all known", InstanceOrigin.TLDR in lifecycle._NO_DIRECTIVE_ORIGINS)
    now = {"id": "s", "text": GO, "run": "q-1", "at": 0}
    answered = lambda typed, began=None: suggest.answered(now, typed, began=began)  # noqa: E731
    check("as it was", answered(GO, "s") == "as_it_was" and answered(GO) == "as_it_was")
    check("spaces do not count", answered("  Go, and  leave the old button in ") == "as_it_was")
    check("one letter does", answered(GO + ".", "s") == "changed")
    check("something else", answered("No") == "not" and answered("No", "older") == "not")
    check("nothing stood there", suggest.answered(None, GO, began="s") is None)


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
