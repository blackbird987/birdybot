"""Entry point: python -m bot"""

import asyncio
import os
import sys


def main():
    # Guard for pythonw.exe (headless) — stdout/stderr are None
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    from bot.app import run

    # Windows default is ProactorEventLoop which supports subprocesses.
    # Do NOT set WindowsSelectorEventLoopPolicy — it breaks subprocess support.
    # run() returns an exit status only when it refuses to start (another
    # copy holds the PID lock, see bot.app.ALREADY_RUNNING_EXIT_CODE); every
    # normal shutdown returns None and exits 0 as before.
    sys.exit(asyncio.run(run()) or 0)


if __name__ == "__main__":
    main()
