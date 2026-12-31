#!/usr/bin/env python3
"""A code that lets one more device into the own app, without Discord.

Usage, on the bot's own machine::

    python scripts/app_pair.py

It asks the running bot, and prints the link, the code and until when they work.
The code is nowhere but on this screen. Every device that is in already hears
that a code was made, and again when somebody comes in with it.

It works as the user the bot runs as, and not from inside a sandbox. Linux only.

Harness: ``python scripts/test_app_pair.py``. ``docs/design/app-server.md``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import json
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Not bot.config, like scripts/instances.py: it would make folders of its own.
from bot.app_server.pc_door import ANSWER_SECS, ASK, SOCKET_NAME, folder_in  # noqa: E402
from bot.procutil import install_data_dir, install_root  # noqa: E402

NOT_THERE = ("The bot does not answer here. Is it running, and as the same user? "
             "With APP_PORT=0 the app is off.")


class Problem(Exception):
    """Why there is no code, in words for the owner."""


def ask(data_dir: Path) -> dict:
    if not hasattr(socket, "AF_UNIX"):
        raise Problem("This works on Linux only. Ask for a code in Discord with /app pair.")
    heard = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(ANSWER_SECS + 10)
            sock.connect(str(folder_in(data_dir) / SOCKET_NAME))
            sock.sendall(ASK)
            while more := sock.recv(4096):
                heard += more
    except OSError:
        raise Problem(NOT_THERE) from None
    try:
        answer = json.loads(heard)
    except ValueError:
        raise Problem("The bot stopped before it could answer. Try again when it runs.") from None
    if answer.get("problem"):
        raise Problem(answer["problem"])
    return answer


def in_words(answer: dict) -> str:
    until = time.strftime("%H:%M:%S", time.localtime(answer["until"]))
    return "\n".join(filter(None, (
        f"Open this on the device you want to pair, with Tailscale on:\n\n  {answer['link']}\n",
        f"Or type this code there: {answer['code']}",
        f"It works once, until {until}. That device can then do in the app all that you can.",
        "A newer version of the app is being built. Reload in a few minutes." if answer["outdated"] else "",
        answer["note"].replace("`", ""),
    )))


def main() -> int:
    if len(sys.argv) > 1:
        print(__doc__)
        return 0 if sys.argv[1] in ("-h", "--help") else 2
    try:
        print(in_words(ask(install_data_dir(install_root(ROOT)))))
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
