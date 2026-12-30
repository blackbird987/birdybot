#!/usr/bin/env python3
"""Install the bot's systemd user unit and the launcher in front of it.

    python3 scripts/install_unit.py              show what would change
    python3 scripts/install_unit.py --install    do it, the old files kept as *.old
    python3 scripts/install_unit.py --undo       put the old files back

Writes two files and nothing else: `~/.config/systemd/user/claude-bot.service`
and the copy of `scripts/way_back.py` in `~/.local/share/claude-bot/`. It never
calls `systemctl`: the step that makes systemd read the unit is printed, and the
bot goes over to it at its next restart. Drop-ins are left alone and named.

Why the launcher is a copy: docs/design/way-back.md
"""

import argparse
import difflib
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from bot.procutil import read_dotenv  # noqa: E402  -- standard library only

UNIT = "claude-bot.service"
LAUNCHER = ".local/share/claude-bot/way_back.py"
_SHOW = ("ExecStart,ExecStopPost,Restart,RestartPreventExitStatus,StartLimitIntervalUSec,"
         "WatchdogUSec,NotifyAccess,KillMode,NeedDaemonReload")


def unit_text(repo: Path, home: Path) -> str:
    """The unit in the repo, with this machine's paths for the ones it was written with."""
    text = (HERE / UNIT).read_text(encoding="utf-8")
    was_repo = re.search(r"^WorkingDirectory=(.+)$", text, re.M)[1]
    was_home = re.search(rf'"([^"]+)/{re.escape(LAUNCHER)}"', text)[1]
    # The repo first: its path starts with the home folder.
    text = text.replace(was_repo, "\0repo").replace(was_home, str(home)).replace("\0repo", str(repo))
    return re.sub(r"/run/user/\d+", f"/run/user/{os.getuid()}", text)


def targets(repo: Path, home: Path) -> dict[Path, str]:
    """The files and what belongs in them. The launcher first: the unit needs it."""
    return {home / LAUNCHER:
                (HERE / "way_back.py").read_text(encoding="utf-8"),
            home / ".config/systemd/user" / UNIT: unit_text(repo, home)}


def old_of(path: Path) -> Path:
    return path.with_name(path.name + ".old")


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def replace(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def problems(repo: Path, home: Path) -> list[str]:
    found = []
    if (repo / ".git").is_file():
        found.append(f"{repo} is a worktree, which goes away. Name the main checkout with --repo.")
    if not (repo / ".venv/bin/python3").exists():
        found.append(f"{repo}/.venv/bin/python3 is not there.")
    for name in (".env", ".env.linux"):
        value = read_dotenv(repo, name).get("DATA_DIR")
        if value and (repo / value).resolve() != (repo / "data").resolve():
            found.append(f"DATA_DIR in {name} is not {repo}/data, the only place the launcher knows.")
    if any(c in str(p) for p in (repo, home) for c in "\"'$%\\ \n"):
        found.append("A space, quote, $ or % in the path does not work in the unit.")
    return found


def show_next(home: Path) -> None:
    drop_ins = sorted((home / ".config/systemd/user" / f"{UNIT}.d").glob("*.conf"))
    if drop_ins:
        print("Left alone, and still added to the unit: " + ", ".join(d.name for d in drop_ins))
    print("\nMake systemd read it (the bot keeps running):\n    systemctl --user daemon-reload"
          "\nThen restart the bot the usual way, and look at what holds:"
          f"\n    systemctl --user show claude-bot -p {_SHOW}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--dry-run", action="store_true", help="show the difference (the default)")
    what.add_argument("--install", action="store_true")
    what.add_argument("--undo", action="store_true")
    parser.add_argument("--repo", type=Path, default=HERE.parent, help="the checkout to run")
    args = parser.parse_args(argv)
    repo, home = args.repo.resolve(), Path.home()
    files = targets(repo, home)

    if args.undo:
        return undo(files, home)

    wrong = problems(repo, home)
    for problem in wrong:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    changed = {path: text for path, text in files.items() if read(path) != text}
    if not args.install:
        for path, text in changed.items():
            sys.stdout.writelines(difflib.unified_diff(
                read(path).splitlines(True), text.splitlines(True), str(path), "new"))
        print(f"\n{len(changed)} file(s) would change. Nothing was written; --install does it."
              if changed else "Installed as it is in this checkout.")
        return 1 if wrong else 0
    if wrong:
        print("Nothing was written.", file=sys.stderr)
        return 1
    if not changed:
        print("Installed as it is in this checkout.")
        return 0
    for path, text in changed.items():
        if path.exists():
            replace(old_of(path), read(path))
        else:
            old_of(path).unlink(missing_ok=True)    # not of the file that is new now
        replace(path, text)
        print(f"written: {path}")
    show_next(home)
    return 0


def undo(files: dict[Path, str], home: Path) -> int:
    """The unit first, so it never names a launcher that is gone. A launcher with
    nothing before it stays: without the unit nothing runs it."""
    done = 0
    for path in reversed(files):
        if old_of(path).exists():
            os.replace(old_of(path), path)
            print(f"put back: {path}")
            done += 1
    if not done:
        print("There is no old file to put back.", file=sys.stderr)
        return 1
    show_next(home)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
