"""Claude Code's usage statistics stay off, and a session cannot send mail.

Both hold for every session the bot starts: the first through the environment each
CLI gets a copy of, the second through the denied tools on its command line. The CLI
opts out on ANY value, "0" too, so an empty one is the only way to turn it back on.

Nothing is spawned but Python: the runner and the title call stop at a fake spawn.
Run: python scripts/test_statistics_off.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

# No path map: importing the config must not write a root marker anywhere.
os.environ.setdefault("BOT_PATHS_DISABLED", "1")
NAMES = ("DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING")
# This process may itself have been started by a bot that sets them.
for _n in NAMES:
    os.environ.pop(_n, None)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config
# The checks below are about the default, whatever this machine's own .env says.
for _n in NAMES:
    os.environ[_n] = "1"

from bot.claude import sandbox
from bot.claude.provider import _CLAUDE, MAIL_SEND_TOOLS
from bot.claude.runner import ClaudeRunner
from bot.claude.types import Instance, InstanceStatus, InstanceType, RunResult
from bot.discord import titles

_failures: list[str] = []


def check(label: str, cond: bool) -> None:
    print(f"  {'ok:  ' if cond else 'FAIL:'} {label}")
    if not cond:
        _failures.append(label)


def off(env: dict | None) -> bool:
    return bool(env) and all(env.get(name) for name in NAMES)


def instance(mode: str = "explore", bash: str = "full", repo: str = "") -> Instance:
    return Instance(
        id="q-test", name=None, instance_type=InstanceType.QUERY, prompt="x",
        repo_name="r", repo_path=repo, status=InstanceStatus.RUNNING, mode=mode,
        bash_policy=bash,
    )


def loaded_with(dotenv_text: str) -> dict:
    """What the real config leaves in the environment when .env holds this."""
    with tempfile.TemporaryDirectory(prefix="statistics_off_") as tmp:
        env_file = Path(tmp) / "env"
        env_file.write_text(dotenv_text, encoding="utf-8")
        code = (
            "import json, os, sys, dotenv\n"
            "real = dotenv.load_dotenv\n"
            "dotenv.load_dotenv = lambda *a, **k: real(sys.argv[1], override=True)\n"
            "import bot.config\n"
            f"print(json.dumps({{n: os.environ.get(n) for n in {NAMES!r}}}))\n"
        )
        env = {k: v for k, v in os.environ.items() if k not in NAMES}
        env["BOT_SCRATCH_DATA_DIR"] = str(Path(tmp) / "data")
        done = subprocess.run(
            [sys.executable, "-c", code, str(env_file)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )
    if done.returncode:
        print(done.stderr[-2000:])
        return {}
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_config() -> None:
    print("the setting")
    check("off with nothing in .env", loaded_with("") == dict.fromkeys(NAMES, "1"))
    both = loaded_with("DISABLE_TELEMETRY=\nDISABLE_ERROR_REPORTING=\n")
    check("an empty value in .env keeps statistics on", both == dict.fromkeys(NAMES, ""))
    one = loaded_with("DISABLE_TELEMETRY=\n")
    check("one turned on leaves the other off", one == {NAMES[0]: "", NAMES[1]: "1"})


class _FakeStdin:
    def write(self, data): ...
    async def drain(self): ...
    def close(self): ...
    async def wait_closed(self): ...


class _FakeProc:
    pid = 0x7FFFFFF0  # above any pid Linux hands out
    returncode = 0
    stdin = _FakeStdin()
    stdout = stderr = None

    def kill(self): ...

    async def wait(self):
        return 0


async def test_runs() -> None:
    print("each kind of run gets it")
    seen: list[dict] = []

    async def fake_spawn(*args, **kwargs):
        if "-p" in args:
            seen.append(kwargs.get("env") or {})
        return _FakeProc()

    async def fake_stream(proc, inst, on_progress, on_stall, **kw):
        return RunResult(is_error=False, session_id="s", result_text="ok")

    with tempfile.TemporaryDirectory(prefix="statistics_off_") as tmp:
        runner = ClaudeRunner()
        runner._stream_output = fake_stream  # type: ignore[assignment]
        with mock.patch.object(asyncio, "create_subprocess_exec", fake_spawn), \
                mock.patch.object(config, "CLAUDE_ACCOUNTS", []):
            await runner.run(instance(repo=tmp))
    check("a normal run", len(seen) == 1 and off(seen[0]))

    seen.clear()

    async def stop_here(*args, **kwargs):
        seen.append(kwargs.get("env") or {})
        raise OSError("far enough")

    with mock.patch.object(asyncio, "create_subprocess_exec", stop_here), \
            mock.patch.object(titles, "log"):
        await titles.generate_title_text("p", account="/tmp/none")
    check("a title run", len(seen) == 1 and off(seen[0]))


def test_sandbox() -> None:
    print("the sandbox leaves it alone")
    for where, names in (("not in .env", set()), ("named in .env", set(NAMES))):
        env = {**os.environ, "BOT_THING": "x"}
        with mock.patch.object(sandbox, "env_file_names", lambda: names | {"BOT_THING"}):
            strip, deny = sandbox.names_to_strip(env)
        sandbox.apply_env(env, SimpleNamespace(strip_names=strip, tmp_dir="/t", cache_dir="/c"))
        check(f"a sandboxed run, {where}", off(env) and "BOT_THING" not in env)
        check(f"and Bash is not refused it, {where}", not set(NAMES) & set(deny))


def denied(mode: str, bash: str = "full", **kw) -> list[str]:
    args = {"system_prompt_file": None, "system_prompt_inline": None,
            "api_fallback": False, "api_key_file": None, **kw}
    cmd = _CLAUDE.build_command(instance(mode, bash), binary="claude", **args)
    if cmd.count("--disallowed-tools") != 1:
        return []
    return cmd[cmd.index("--disallowed-tools") + 1].split(",")


def test_mail() -> None:
    print("mail is a draft first")
    check("send, reply and forward are the three", {n.rsplit("__", 1)[1] for n in MAIL_SEND_TOOLS}
          == {"send_message", "reply", "forward"})
    for mode in ("explore", "plan", "build"):
        got = denied(mode)
        check(f"sending is denied in {mode} mode", set(MAIL_SEND_TOOLS) <= set(got))
        check(f"drafting is not, in {mode} mode", not any("draft" in name for name in got))
    check("build mode loses nothing else", set(denied("build")) == set(MAIL_SEND_TOOLS))
    check("explore keeps its own floor", _CLAUDE.code_change_tools <= set(denied("explore")))
    check("Bash off still counts", "Bash" in denied("build", "none"))
    check("a sandboxed run too", set(MAIL_SEND_TOOLS) <= set(denied("build", sandbox_settings_file="/s")))


test_config()
asyncio.run(test_runs())
test_sandbox()
test_mail()

if _failures:
    print(f"\n{len(_failures)} FAILED")
    sys.exit(1)
print("\nAll passed")
