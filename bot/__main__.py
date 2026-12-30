"""Entry point: python -m bot"""

import asyncio
import os
import sys
from pathlib import Path


def main():
    # Guard for pythonw.exe (headless): stdout/stderr are None
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    # The launcher points Python at a kept version with this (scripts/way_back.py).
    # A session that inherited it would import the bot's code instead of its own.
    here = str(Path(__file__).resolve().parent.parent)
    if os.environ.get("PYTHONPATH") == here:
        del os.environ["PYTHONPATH"]

    from bot import config
    from bot.app import run

    # Only for bot/start_check.py. A real bot with it would run on an empty state.
    if config.SCRATCH_DATA_DIR:
        sys.exit(f"{config.SCRATCH_DATA_DIR_VAR} is set: "
                 "that is for the start check, not for a bot")

    # Windows default is ProactorEventLoop which supports subprocesses.
    # Do NOT set WindowsSelectorEventLoopPolicy: it breaks subprocess support.
    # run() returns an exit status only when it refuses to start (another
    # copy holds the PID lock, see bot.app.ALREADY_RUNNING_EXIT_CODE); every
    # normal shutdown returns None and exits 0 as before.
    sys.exit(asyncio.run(run()) or 0)


if __name__ == "__main__":
    main()
