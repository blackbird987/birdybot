#!/usr/bin/env python3
"""Harness for `scripts/install_unit.py`: a scratch home and a stand-in
`systemctl` that may never be called. docs/design/way-back.md

    python scripts/test_install_unit.py
"""

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILS: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if not ok else ""))
    if not ok:
        FAILS.append(label)


def files(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): p.read_text() for p in folder.rglob("*") if p.is_file()}


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="install-unit-") as tmp:
        home, repo, tools = Path(tmp) / "home", Path(tmp) / "repo", Path(tmp) / "bin"
        units = home / ".config/systemd/user"
        for folder in (units / "claude-bot.service.d", repo / ".git", repo / ".venv/bin", tools):
            folder.mkdir(parents=True)
        (repo / ".venv/bin/python3").touch()
        unit, launcher = units / "claude-bot.service", home / ".local/share/claude-bot/way_back.py"
        unit.write_text("[Service]\nExecStart=the unit from before\n")
        (units / "claude-bot.service.d/50-own.conf").write_text("[Service]\nMemoryLow=1G\n")
        called = Path(tmp) / "called"
        (tools / "systemctl").write_text(f"#!/bin/sh\necho \"$@\" >> {called}\n")
        (tools / "systemctl").chmod(0o755)

        def run(*args: str, at: Path = repo):
            return subprocess.run(
                [sys.executable, str(HERE / "install_unit.py"), "--repo", str(at), *args],
                capture_output=True, text=True,
                env={**os.environ, "HOME": str(home), "PATH": f"{tools}:{os.environ['PATH']}"})

        before = files(home)
        done = run()
        check("without a word it only shows the difference",
              done.returncode == 0 and files(home) == before and "-ExecStart=the unit from before" in done.stdout
              and f'start "{repo}"' in done.stdout and "Nothing was written" in done.stdout, done.stdout + done.stderr)

        done = run("--install")
        text = unit.read_text()
        check("--install writes the unit and the launcher",
              done.returncode == 0 and launcher.read_text() == (HERE / "way_back.py").read_text()
              and str(launcher) in text and str(repo) in text, done.stderr)
        shipped = (HERE / "claude-bot.service").read_text()
        theirs = shipped.split("WorkingDirectory=")[1].splitlines()[0]
        check("with this machine's paths and none of the ones it was written with",
              str(Path(theirs).parent.parent) not in text and f"/run/user/{os.getuid()}" in text, text)
        check("the old unit is next to it", (units / "claude-bot.service.old").read_text()
              == before[".config/systemd/user/claude-bot.service"])
        check("it says what is next, and names the drop-in it left alone",
              "systemctl --user daemon-reload" in done.stdout and "50-own.conf" in done.stdout
              and files(units / "claude-bot.service.d") == {"50-own.conf": "[Service]\nMemoryLow=1G\n"})
        after = files(home)
        again = run("--install")
        check("a second time changes nothing, the old unit stays the old one",
              again.returncode == 0 and files(home) == after and "Installed as it is" in again.stdout)

        done = run("--undo")
        check("--undo puts the old unit back",
              done.returncode == 0 and unit.read_text() == before[".config/systemd/user/claude-bot.service"]
              and "daemon-reload" in done.stdout, done.stderr)
        check("nothing left to undo is said", run("--undo").returncode == 1)

        now = files(home)
        (repo / ".env").write_text("DATA_DIR=/somewhere/else\n")
        check("data in another place: refused, nothing written",
              run("--install").returncode == 1 and files(home) == now)
        for value in ("data", str(repo / "data")):
            (repo / ".env").write_text(f"DATA_DIR={value}\n")
            check(f"DATA_DIR={'data' if value == 'data' else 'the same, in full'} is fine", run().returncode == 0)
        tree = Path(tmp) / "tree"
        (tree / ".venv/bin").mkdir(parents=True)
        (tree / ".venv/bin/python3").touch()
        (tree / ".git").write_text("gitdir: elsewhere\n")
        done = run("--install", at=tree)
        check("a worktree is refused", done.returncode == 1 and "worktree" in done.stderr and files(home) == now)
        check("systemctl was never called", not called.exists())
    print(f"\n{len(FAILS)} check(s) failed: {FAILS}" if FAILS else "\nAll install checks passed.")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
