#!/usr/bin/env python3
"""What one save of the state costs, on this disk, in a scratch folder.

Times the finished ``StateStore`` with an invented state of about the size of a
busy bot's: how long ``save()`` holds its caller, and how long until the snapshot
is on disk. Without the writer thread, with it, and with ``wait=True``; on an idle
disk and next to one process that keeps writing. Also what the fsync adds to
rewriting a history file of 27 MB (``history.clear_branch``).

    python scripts/bench_state_save.py [--saves 40]

About a minute. Nothing outside its scratch folder is read or written.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import fsutil  # noqa: E402
from bot.claude.types import InstanceType  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

# 32 MB at a time, forced to disk, one short pause in between: a build or a
# download next door. It rewrites one file, so it never takes more than that.
_LOAD = """
import os, sys, time
block = os.urandom(1 << 20)
while True:
    with open(sys.argv[1], "wb") as f:
        for _ in range(32):
            f.write(block)
        f.flush(); os.fsync(f.fileno())
    time.sleep(0.05)
"""


def spread(ms: list[float]) -> str:
    ms = sorted(ms)
    return f"p50 {ms[len(ms) // 2]:6.1f}  p95 {ms[int(len(ms) * 0.95)]:6.1f}  max {ms[-1]:6.1f}"


def run(store: StateStore, saves: int, *, wait: bool) -> tuple[list[float], list[float]]:
    held, on_disk = [], []
    for _ in range(saves):
        began = time.perf_counter()
        store.save(wait=wait)
        held.append((time.perf_counter() - began) * 1000)
        while store._number != store._written:
            time.sleep(0.0005)
        on_disk.append((time.perf_counter() - began) * 1000)
        time.sleep(0.1)
    return held, on_disk


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--saves", type=int, default=40)
    args = ap.parse_args()
    logging.disable(logging.INFO)
    # Not in /tmp: that is memory on many machines.
    home = Path.home() / ".cache"
    home.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="state-save-bench-", dir=home) as d:
        tmp = Path(d)
        store = StateStore(tmp / "state.json", tmp / "results")
        for _ in range(220):
            store.create_instance(InstanceType.QUERY, "count the apples " * 950)
        store.save()
        print(f"state: {(tmp / 'state.json').stat().st_size / 1e6:.2f} MB, {args.saves} saves each, ms")
        began = time.perf_counter()
        for _ in range(20):
            store._serialize()
        print(f"serialising alone: {(time.perf_counter() - began) * 50:.1f}")
        for busy in (False, True):
            load = subprocess.Popen([sys.executable, "-c", _LOAD, str(tmp / "load")]) if busy else None
            try:
                time.sleep(1 if busy else 0)
                for name in ("no thread", "thread", "thread, wait=True"):
                    if name != "no thread":
                        store.start_writer()
                    held, on_disk = run(store, args.saves, wait="wait" in name)
                    store.stop_writer()
                    print(f"{'busy' if busy else 'idle'}  {name:18} caller {spread(held)}")
                    if name == "thread":
                        print(f"{'busy' if busy else 'idle'}  {'':18} disk   {spread(on_disk)}")
                text = "x" * 27_000_000
                for name, sync in (("27 MB, no fsync", False), ("27 MB, fsync", True)):
                    took = []
                    for _ in range(5):
                        began = time.perf_counter()
                        if sync:
                            fsutil.atomic_write_text(tmp / "history", text)
                        else:
                            with mock.patch.object(os, "fsync"):
                                fsutil.atomic_write_text(tmp / "history", text)
                        took.append((time.perf_counter() - began) * 1000)
                    print(f"{'busy' if busy else 'idle'}  {name:18} caller {spread(took)}")
            finally:
                if load is not None:
                    load.terminate()
                    load.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
