"""Harness for the rule behind Merge and Discard in the own app.

Pinned here (docs/design/app-server.md, "Merge, discard and stop"):

- a branch is offered by the same rule as fleet ship and "Needs you"
- the instance it is done on is not simply the newest one with the branch: the
  turn that writes the end card copies it and owns nothing
- the message it is done on is the end card's when that is about this branch
- a run that edits the branch from a session of its own (the merge resolver)
  hides the offer
- an action that goes on is known by its branch, whichever instance it was
  tapped on

Run: python scripts/test_branch_offer.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType  # noqa: E402
from bot.engine import branch_actions, recap  # noqa: E402
from bot.engine.chain_git import acting_instance, branch_offer, ship_candidates  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

FAILS: list[str] = []
TMP = tempfile.TemporaryDirectory(prefix="branch_offer_")
REPO, TREE = Path(TMP.name) / "harbor", Path(TMP.name) / "tree"
TREE.mkdir()
(REPO / ".git" / "worktrees" / TREE.name).mkdir(parents=True)  # what git keeps for a registered one
BRANCH, THREAD = "claude-bot/t-1", "100"


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        print(f"        {detail!r}"[:800])
        FAILS.append(label)


def inst(iid: str, *, session: str | None = "s-1", branch: str | None = BRANCH, repo: str = "harbor",
         status: InstanceStatus = InstanceStatus.COMPLETED,
         origin: InstanceOrigin = InstanceOrigin.BUILD, **fields: object) -> Instance:
    return Instance(
        id=iid, name=None, instance_type=InstanceType.TASK, prompt="", repo_name=repo, repo_path=str(REPO),
        status=status, session_id=session, branch=branch, original_branch="master",
        worktree_path=str(TREE) if branch else None, origin=origin, **fields)  # type: ignore[arg-type]


def offer(instances: list[Instance], **over: object):  # noqa: ANN201
    given: dict = {"instances": instances, "chained": (), "running": frozenset(), "pending": (),
                   "card_instance": None, "in_flight": frozenset(), "ahead": lambda *_: 1}
    return branch_offer(over.pop("session", "s-1"), **(given | over))  # type: ignore[arg-type]


def named(found) -> str | None:  # noqa: ANN001
    return found.inst.id if found else None


BUILD, DONE = inst("t-1"), inst("t-2", origin=InstanceOrigin.DONE)
RECAP = inst("q-3", origin=InstanceOrigin.RECAP)
TLDR, JUDGE = inst("q-4", origin=InstanceOrigin.TLDR), inst("q-5", origin=InstanceOrigin.JUDGE)
RESOLVER = {"session": "s-9", "origin": InstanceOrigin.RESOLVE_MERGE}


def test_which_instance() -> None:
    print("\nWhich instance")
    held = [RECAP, DONE, BUILD]  # newest first, as the store gives them
    [(_, _, ready, _)] = ship_candidates(None, [("", "s-1", "")], is_active=lambda _s: False,
                                         ahead=lambda *_: 1, instances=held, chained=())
    check(ready is RECAP, "the newest one with the branch is the end card's own turn", ready.id)
    check(named(offer(held, card_instance="t-2")) == "t-2", "the end card names the build it is about")
    check(named(offer(held)) == "t-2", "without a card it is still the newest turn that built")
    check(named(offer([JUDGE, TLDR, *held], card_instance="t-2")) == "t-2", "a summary or a judge on top changes nothing")
    check(named(offer([JUDGE, TLDR, *held])) == "t-2", "nor without a card")
    check(named(offer(held, card_instance="t-2", pending=("t-1",))) == "t-1", "a merge that waits goes first: its retry and the resolver use that id")

    other = inst("t-7", branch="claude-bot/t-7")
    check(named(offer([other, BUILD], card_instance="t-1")) == "t-7", "a card about another branch says nothing about this one")
    check(named(offer([DONE, BUILD], card_instance="gone", pending=("gone",))) == "t-2", "nor does one whose instance is gone")
    gone = inst("t-8", branch=None)
    check(named(offer([gone, BUILD], card_instance="t-8", pending=("t-8",))) == "t-1", "an instance whose branch is gone is never chosen")
    same_name = inst("t-9", repo="ferry")
    check(named(offer([BUILD, same_name], pending=("t-9",))) == "t-1", "nor one with a branch of that name in another project")

    # The resolver is done, and it has the branch too. Its session is not this thread's.
    resolver = inst("t-6", **RESOLVER)
    check(named(offer([resolver, BUILD])) == "t-1", "nor the resolver once it is done")
    only_helper = offer([RECAP])
    check(only_helper is None, "nothing but a helper has it: no offer", only_helper)
    check(acting_instance([], session_id="s-1", repo="harbor", branch=BRANCH, pending=(), card_instance=None) is None, "nothing left gives none")


def test_offered_or_not() -> None:
    print("\nOffered or not")
    check(named(offer([BUILD])) == "t-1" and not offer([BUILD]).busy, "a finished build with commits")
    stray = inst("t-1")
    stray.worktree_path = str(REPO)
    for label, instances, over in (
        ("no session", [BUILD], {"session": None}),
        ("another session", [BUILD], {"session": "s-2"}),
        ("a stored chain", [BUILD], {"chained": ("s-1",)}),
        ("a run in the session", [inst("q-2", status=InstanceStatus.RUNNING), BUILD], {"running": {"q-2"}}),
        ("no commits", [BUILD], {"ahead": lambda *_: 0}),
        ("no branch any more", [inst("t-1", branch=None)], {}),
        ("a worktree git does not know", [stray], {}),
        ("the resolver at work", [inst("t-6", status=InstanceStatus.RUNNING, **RESOLVER), BUILD], {"running": {"t-6"}}),
    ):
        check(offer(instances, **over) is None, f"not with {label}")
    elsewhere = inst("t-6", status=InstanceStatus.RUNNING, **(RESOLVER | {"branch": "claude-bot/t-5"}))
    check(named(offer([elsewhere, BUILD], running={"t-6"})) == "t-1", "a resolver of another branch is no reason")
    judge = inst("q-9", session="s-8", status=InstanceStatus.RUNNING, origin=InstanceOrigin.JUDGE)
    check(named(offer([judge, BUILD], running={"q-9"})) == "t-1", "nor a judge, which only reads")


def test_in_flight() -> None:
    print("\nGoing on")
    with branch_actions.branch_action_slot(RECAP) as claimed:
        check(claimed and offer([RECAP, DONE], in_flight=branch_actions.branches_in_flight()).busy,
              "known by the branch, also when another instance was tapped")
        with branch_actions.branch_action_slot(RECAP) as again:
            check(not again, "the same instance still can't be tapped twice")
        merging = inst("t-1")
        with branch_actions.branch_action_slot(merging):
            merging.branch = None  # a merge clears it before it is over
            check(("harbor", BRANCH) in branch_actions.branches_in_flight(), "and kept until it is over")
    check(not branch_actions.branches_in_flight(), "then it is gone", branch_actions.branches_in_flight())
    first, second = (branch_actions.announce_branch_action(BUILD) for _ in range(2))
    first()
    check(offer([BUILD], in_flight=branch_actions.branches_in_flight()).busy, "one that was accepted counts before it starts")
    second()
    check(not branch_actions.branches_in_flight(), "until it is over")
    with branch_actions.branch_action_slot(inst("t-4", branch=None)):
        check(not branch_actions.branches_in_flight(), "an instance without a branch says nothing about one")


def test_message() -> None:
    print("\nWhich message")
    folder = Path(TMP.name) / "store"
    store = StateStore(folder / "state.json", folder / "results")
    card = {"msg_id": "900", "instance_id": "t-2", "held": True, "branch_instance_id": None, "open_items": []}
    build = inst("t-1", message_ids={"discord": ["41", "42"]})
    done = inst("t-2", origin=InstanceOrigin.DONE, message_ids={"discord": ["51"]}, card_left_out=True)
    for i in (build, done):
        store.update_instance(i)

    def of(which: Instance, rec: dict | None = None) -> str | None:
        store._recaps.pop(THREAD, None)
        if rec:
            store.put_recap(THREAD, rec)
        return recap.branch_message_id(store, THREAD, which, "discord")

    check(of(done, card) == "900", "the end card")
    check(of(build, card) == "900", "also when another instance of its branch is acted on")
    check(of(done, card | {"held": False}) == "900", "also after Close, which leaves the row on it")
    check(recap.card_instance_id(card | {"held": False}) == "t-2", "and its instance is still named")
    check(of(done, card | {"instance_id": "q-8", "branch_instance_id": "t-2"}) == "900", "a card that carries the branch of an earlier one")
    check(of(build) == "42", "without a card, the last message of the instance")
    check(of(done) is None, "but not when that is only a status line")
    check(of(build, card | {"instance_id": "gone"}) == "42", "a card about something that is gone does not count")
    check(of(inst("t-3")) is None, "an instance that never posted has none")
    done.branch = None
    store.update_instance(done)
    check(of(build, card) == "42", "nor does a card whose branch is resolved")


if __name__ == "__main__":
    for test in (test_which_instance, test_offered_or_not, test_in_flight, test_message):
        test()
    print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
    sys.exit(1 if FAILS else 0)
