"""A session without Bash is told so, once, whoever it runs for.

The notice sat inside the guests' part of the system prompt. The bot's own
reviewers run in the owner's name, so they never saw it and called Bash 20 to 30
times a week.

Run: python scripts/test_bash_off_notice.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import config
from bot.claude.provider import _CLAUDE
from bot.claude.runner import ClaudeRunner
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType

_failures: list[str] = []


def check(label: str, cond: bool) -> None:
    print(f"  {'ok:  ' if cond else 'FAIL:'} {label}")
    if not cond:
        _failures.append(label)


def instance(bash: str, mode: str, owner: bool = True, origin=InstanceOrigin.DIRECT) -> Instance:
    return Instance(
        id="t-test", name=None, instance_type=InstanceType.TASK, prompt="x",
        repo_name="", repo_path="", status=InstanceStatus.RUNNING, mode=mode,
        branch="claude-bot/t-test", bash_policy=bash, is_owner_session=owner, origin=origin,
    )


runner = ClaudeRunner()
runner._build_location_block = lambda inst: ""  # type: ignore[method-assign]
runner._build_master_context_block = lambda inst: ""  # type: ignore[method-assign]


def count(**kw) -> int:
    return runner._build_system_prompt(instance(**kw)).count(config.BASH_OFF_NOTICE)


print("told once when Bash is off")
check("an owner's reviewer", count(bash="none", mode="explore") == 1)
check("a guest", count(bash="none", mode="explore", owner=False) == 1)
check("plan mode", count(bash="none", mode="plan") == 1)
for origin in (InstanceOrigin.JUDGE, InstanceOrigin.PLAN_CHECK, InstanceOrigin.STEPBACK):
    check(f"{origin.value}, which has a prompt of its own",
          count(bash="none", mode="explore", origin=origin) == 1)

print("not told when Bash is there")
check("an owner exploring", count(bash="full", mode="explore") == 0)
check("a guest with the allowlist", count(bash="allowlist", mode="explore", owner=False) == 0)
check("a build", count(bash="full", mode="build") == 0)

print("the notice matches what the session is started with")
cmd = _CLAUDE.build_command(
    instance("none", "explore"), binary="claude", system_prompt_file=None,
    system_prompt_inline=None, api_fallback=False, api_key_file=None,
)
off = cmd[cmd.index("--disallowed-tools") + 1].split(",")
check("Bash is off", "Bash" in off)
check("the tools it names are not", not {"Read", "Grep", "Glob"} & set(off))

if _failures:
    print(f"\n{len(_failures)} failed")
    sys.exit(1)
print("\nall passed")
