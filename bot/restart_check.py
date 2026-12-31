"""Whether the version in the checkout may take over: asked before a restart.

Runs `bot/start_check.py` as a process of its own, on a copy of the state, and says
what comes of the answer. Only under the launcher (`bot/way_back.py`): it is what
makes a restart after "could not run" safe. docs/design/way-back.md
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from bot import config, reboot_requests, start_check, way_back
from bot.engine import notices
from bot.platform.formatting import redact_secrets
from bot.textutil import code_block, quoted

log = logging.getLogger(__name__)

TIMEOUT_SECS = 120
# A version that passed is asked again after this: the state has moved on.
_PASS_LASTS_SECS = 900
_SEND_SECS = 30
_WHY_LINES = 6
# Somebody or something else ended it. Any other signal is a crash of its own.
_FROM_OUTSIDE = {signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGKILL", 9),
                 getattr(signal, "SIGHUP", 1)}

PASSES, FAILS, COULD_NOT_RUN = "passes", "fails", "could not run"


@dataclass
class Verdict:
    outcome: str
    why: str = ""
    identity: str = ""


class RestartCheck:
    """One per bot. Called before a restart, True when it may go ahead."""

    def __init__(self, store, runner, get_bot) -> None:
        self._store = store
        self._runner = runner
        self._get_bot = get_bot
        self._one_at_a_time = asyncio.Lock()
        self._passed: tuple[str, float] | None = None
        # One turn per version and thread, or a session that restarts and is sent
        # back would do so for ever.
        self._sent_back: set[tuple[str, str]] = set()
        self._telling: set[asyncio.Task] = set()
        # Why the check of the restart that goes ahead now could not run.
        self.doubt = ""

    async def __call__(self) -> bool:
        if not way_back.active() or self._runner.is_stopping:
            return True         # past the point where the answer could be no
        async with self._one_at_a_time:
            if not self._runner.pending_reboots():
                return False                # sent away while this one waited
            try:
                verdict = await self.look()
            except Exception as exc:
                log.exception("The start check went wrong")
                verdict = Verdict(COULD_NOT_RUN, f"{type(exc).__name__}: {exc}")
            log.info("Start check of %s: %s %s",
                     verdict.identity[:12], verdict.outcome, verdict.why)
            self.doubt = verdict.why if verdict.outcome == COULD_NOT_RUN else ""
            if verdict.outcome == PASSES:
                notices.clear(self._store, "restart_refused")
            if verdict.outcome != FAILS:
                return True
            asked = reboot_requests.asks(*self._runner.pending_reboots())
            # Lifts the drain, so what was held starts in this process.
            self._runner.clear_reboots()
            # A task of its own: the line above ends the one this may run in.
            telling = asyncio.create_task(self._tell(verdict, asked))
            self._telling.add(telling)
            telling.add_done_callback(self._telling.discard)
            return False

    # --- The check ---

    async def look(self) -> Verdict:
        here = await asyncio.to_thread(way_back.identity)
        if here is None:
            return Verdict(COULD_NOT_RUN, "git could not say which version this is")
        if here == way_back.bad().get("identity"):
            # Known not to start. The launcher takes the last good one again.
            return Verdict(PASSES, "the last good version starts again", here)
        if self._passed and self._passed[0] == here \
                and time.monotonic() - self._passed[1] < _PASS_LASTS_SECS:
            return Verdict(PASSES, "looked at before", here)
        outcome, why = await self._try(config.CHECKOUT_ROOT)
        if outcome == "timeout":
            kept = await asyncio.to_thread(way_back.good_copy)
            again, _ = await self._try(kept) if kept else (COULD_NOT_RUN, "")
            if again == PASSES:
                outcome, why = FAILS, f"it hangs: not ready within {TIMEOUT_SECS} seconds"
            else:
                outcome, why = COULD_NOT_RUN, f"it took longer than {TIMEOUT_SECS} seconds"
        if outcome == PASSES:
            self._passed = (here, time.monotonic())
        return Verdict(outcome, why, here)

    async def _try(self, code: Path) -> tuple[str, str]:
        """Run the check with the code in *code*. "timeout" is an answer too."""
        self._store.save(wait=True)
        before = self._held()
        scratch = await asyncio.to_thread(self._scratch)
        try:
            now = self._held()
            expected = {what: min(count, now[what]) for what, count in before.items()}
            env = {k: v for k, v in os.environ.items()
                   if k != "NOTIFY_SOCKET" and not k.startswith("WATCHDOG_")}
            env.update({"PYTHONPATH": str(code), config.SCRATCH_DATA_DIR_VAR: str(scratch)})
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-B", "-P", "-m", "bot.start_check", cwd=scratch, env=env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            try:
                async with asyncio.timeout(TIMEOUT_SECS):
                    out, err = await process.communicate()
            except TimeoutError:
                return "timeout", ""
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            return self._judge(process.returncode, out, err, expected)
        except OSError as exc:
            return COULD_NOT_RUN, str(exc)
        finally:
            await asyncio.to_thread(shutil.rmtree, scratch, True)

    def _held(self) -> dict[str, int]:
        return start_check.counts(self._store, self._get_bot())

    @staticmethod
    def _scratch() -> Path:
        folder = way_back.folder()
        folder.mkdir(parents=True, exist_ok=True)
        for left in folder.glob("check-*"):     # of a bot that ended during one
            shutil.rmtree(left, ignore_errors=True)
        scratch = Path(tempfile.mkdtemp(prefix="check-", dir=folder))
        shutil.copyfile(config.STATE_FILE, scratch / "state.json")
        return scratch

    @staticmethod
    def _judge(code: int, out: bytes, err: bytes, expected: dict[str, int]) -> tuple[str, str]:
        lines = [line for line in err.decode("utf-8", "replace").splitlines() if line.strip()]
        why = redact_secrets("\n".join(lines[-_WHY_LINES:]))
        if code == start_check.COULD_NOT_RUN:
            return COULD_NOT_RUN, why
        if code < 0:
            outcome = COULD_NOT_RUN if -code in _FROM_OUTSIDE else FAILS
            return outcome, f"ended by signal {-code}\n{why}".strip()
        if code != start_check.PASSES:
            return FAILS, why or f"it ended with status {code}"
        try:
            found = json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])
            lost = [f"{found[what]} of {count} {what}"
                    for what, count in expected.items() if found[what] < count]
        except (ValueError, KeyError, IndexError, TypeError):
            return FAILS, "it did not say what it found"
        return (FAILS, "it finds only " + ", ".join(lost)) if lost else (PASSES, "")

    # --- What it means for whoever asked ---

    async def _tell(self, verdict: Verdict, asked: list[dict]) -> None:
        last = verdict.why.strip().rpartition("\n")[2]
        await notices.tell(
            self._store, "restart_refused", "bot",
            f"Version {verdict.identity[:12]} does not start: {last or 'it did not say why'}",
            send=lambda: self._tell_discord(verdict, asked))

    async def _tell_discord(self, verdict: Verdict, asked: list[dict]) -> None:
        bot = self._get_bot()
        if bot is None:
            return
        version = verdict.identity[:12]
        text = (f"⚠️ **No restart: version `{version}` does not start.** This version goes on, "
                f"and what was waiting starts again.\n{code_block(verdict.why[-1200:])}"
                "Restart anyway: `systemctl --user restart claude-bot` on the machine.")
        places = [str(bot._lobby_channel_id or "")]
        places += [a["channel_id"] for a in asked if a["platform"] in ("", "discord")]
        for place in dict.fromkeys(p for p in places if p):
            try:
                async with asyncio.timeout(_SEND_SECS):
                    await bot.messenger.send_text(place, text)
            except Exception:
                log.exception("Could not say in %s that there is no restart", place)
        for ask in reboot_requests.resumes({"requests": asked}):
            key = (verdict.identity, ask["channel_id"])
            if not ask["resume_prompt"] or key in self._sent_back:
                continue
            self._sent_back.add(key)
            await bot.dispatch_resume(ask["channel_id"], refused_prompt(verdict, ask))


def refused_prompt(verdict: Verdict, ask: dict) -> str:
    return (
        "The restart you asked for did not happen. The version in the main checkout "
        f"({verdict.identity[:12]}) failed the start check, so the bot still runs the version "
        "from before and your change is not live. What the check said:\n\n"
        f"{verdict.why}\n\n"
        "Find the cause and repair it, or say what is needed. Do not ask for another "
        "restart before the version is a different one. For afterwards you had left this "
        "for yourself, which does not apply yet:\n\n" + quoted(ask["resume_prompt"]))
