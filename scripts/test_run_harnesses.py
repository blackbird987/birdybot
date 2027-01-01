#!/usr/bin/env python3
"""The runner's three lanes: nothing is lost, and each runs one at a time.

Runs scripts/run_harnesses.py over a folder of tiny fake harnesses that write
down when they start and stop.

Run: python scripts/test_run_harnesses.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import contextlib
import io
import sys
import tempfile
from pathlib import Path
from unittest import mock

import run_harnesses as runner

FAILS: list[str] = []

FAKE = """\
import sys, time
from pathlib import Path
at = Path({log!r}) / Path(sys.argv[0]).stem
start = time.time()
print("started", at.name, flush=True)
time.sleep({secs})
at.write_text(f"{{start}} {{time.time()}}")
print("said by", at.name)
sys.exit({code})
"""


def check(label: str, ok: object, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


def run(fakes: dict[str, tuple[float, int]], beside: set[str], *args: str,
        opt_out: dict[str, str] | None = None, waiting: set[str] = frozenset()) -> tuple[int, str, dict[str, tuple[float, float]]]:
    """(exit code, output, when each one ran) for a folder of fake harnesses."""
    with tempfile.TemporaryDirectory() as folder:
        scripts, log = Path(folder) / "scripts", Path(folder) / "log"
        scripts.mkdir()
        log.mkdir()
        for name, (secs, code) in fakes.items():
            (scripts / f"{name}.py").write_text(FAKE.format(log=str(log), secs=secs, code=code), encoding="utf-8")
        out = io.StringIO()
        with (mock.patch.object(runner, "SCRIPTS", scripts),
              mock.patch.object(runner, "BESIDE", dict.fromkeys(beside, "a reason")),
              mock.patch.object(runner, "WAITING", dict.fromkeys(waiting, "a reason")),
              mock.patch.object(runner, "OPT_OUT", opt_out or {}),
              mock.patch.object(sys, "argv", ["run_harnesses.py", *args]),
              contextlib.redirect_stdout(out)):
            code = runner.main()
        times = {p.name: tuple(map(float, p.read_text().split())) for p in log.iterdir()}
    return code, out.getvalue(), times


def overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def main() -> int:
    names = {p.stem for p in runner.discover()}
    aside = {*runner.BESIDE, *runner.WAITING}
    check("every name in the other lanes is a harness that exists", aside <= names, aside - names)
    check("and in one lane only", not set(runner.BESIDE) & set(runner.WAITING))
    check("a harness that measures memory is in neither",
          not {"test_memory_guard", "test_session_cgroups"} & aside)

    fakes = {"test_a": (0.3, 0), "test_b": (0.3, 0), "test_c": (0.3, 0), "test_slow": (1.5, 0), "test_wait": (0.3, 0)}
    code, out, at = run(fakes, {"test_slow", "test_wait"})
    check("all of them ran and passed", code == 0 and set(at) == set(fakes) and "5 passed, 0 failed" in out, out)
    check("the slow one ran next to the others", any(overlap(at["test_slow"], at[x]) for x in ("test_a", "test_b", "test_c")), at)
    check("the first lane is one at a time",
          not any(overlap(at[x], at[y]) for x, y in (("test_a", "test_b"), ("test_b", "test_c"), ("test_a", "test_c"))), at)
    check("the second lane too", not overlap(at["test_slow"], at["test_wait"]), at)

    fakes = {"test_a": (1, 0), "test_slow": (1, 0), "test_w1": (0.3, 0), "test_w2": (0.3, 0)}
    code, out, at = run(fakes, {"test_slow"}, waiting={"test_w1", "test_w2"})
    check("the third lane runs next to both, one at a time, and each of them once",
          code == 0 and "4 passed, 0 failed" in out and overlap(at["test_w1"], at["test_a"])
          and overlap(at["test_w1"], at["test_slow"]) and not overlap(at["test_w1"], at["test_w2"]), (out, at))
    code, out, _ = run({"test_a": (0, 0), "test_w1": (0, 3)}, set(), waiting={"test_w1"})
    check("a failure in the third lane fails the run", code == 1 and "FAIL rc=3: test_w1.py" in out, out)

    code, out, _ = run({"test_a": (0, 0), "test_slow": (0.2, 3)}, {"test_slow"})
    check("a failure in the second lane fails the run",
          code == 1 and "1 passed, 1 failed" in out and "FAIL rc=3: test_slow.py" in out, out)
    check("and its output is shown", "    | said by test_slow" in out, out)

    code, out, _ = run({"test_a": (0, 0), "test_slow": (30, 0)}, {"test_slow"}, "--timeout", "3")
    check("one that hangs there is stopped and fails the run", code == 1 and "TIMEOUT: test_slow.py" in out, out)
    check("and what it said until then is shown", "    | started test_slow" in out, out)

    code, out, at = run({"test_a": (0, 0), "test_slow": (0, 0)}, {"test_slow"}, opt_out={"test_slow": "not here"})
    check("opted out wins over the second lane", code == 0 and "test_slow" not in at and "1 skipped" in out, out)

    real = runner.run_one

    def breaks(python: str, path: Path, timeout: int) -> tuple[str, float, str]:
        if path.stem == "test_slow":
            raise OSError("no more processes")
        return real(python, path, timeout)

    with mock.patch.object(runner, "run_one", breaks):
        try:
            code, out, _ = run({"test_a": (0, 0), "test_slow": (0, 0)}, {"test_slow"})
            check("a crash in the second lane is not swallowed", False, (code, out))
        except OSError:
            check("a crash in the second lane is not swallowed", True)

    print()
    print(f"{len(FAILS)} failure(s)" if FAILS else "All checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
