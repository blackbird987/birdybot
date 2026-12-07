"""Did the build's new tests prove anything? Red before, green after.

A test the build wrote is only evidence if it can say no. This runs each test
file the branch added or changed twice more, outside the worktree:

  before  the branch's version of the test, against the code the branch
          started from. A real failure here is the proof: the test catches
          the bug the change fixes.
  after   the same test against the branch's code (uncommitted work
          included, since sensors run before the commit step). It has to pass,
          or the red-before means nothing.
  old     for a test the branch modified, the *base* version against the
          branch's code. If the old test now fails, the branch changed both
          the behaviour and the test that pinned it: "weakened". Sometimes
          that is the point of the change, which is why this is a label and
          never a block.

Labels, strongest first: weakened, proven, interface only (the test fails
before only because a name it imports does not exist yet, which says nothing
about behaviour), unproven, not supported (the changed tests are not Python
files this knows how to run).

Both trees are scratch copies: the base from ``git archive``, the branch from
``git ls-files -co`` copied off disk. Nothing is ever written into the
worktree, because the worktree is the work under review.

Stdlib only and no ``bot.config`` import, like ``scripts/replay_ab``: the
caller passes in everything that depends on the install (interpreter, scope
wrapper, scratch root, record path). Never raises: every failure comes back
as ``Proof: could not check (<reason>)``.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# --- Classification (shared with scripts/replay_ab/score.py) ---

_INTERFACE_RE = re.compile(
    r"^(ImportError: cannot import name|ModuleNotFoundError: No module named"
    r"|AttributeError: module '[^']+' has no attribute)", re.M)


def classify(res: dict) -> str:
    """pass, fail, or interface: the test could not even reach the behaviour.

    A shipped harness imports the helpers its own build happened to add. A
    replay that fixes the same thing under other names fails it on import,
    which says nothing about whether the behaviour is right. t-9086 was the
    first case: the reference test imports ``format_elapsed`` from
    ``bot.platform.formatting``, and the replay put the same rounding inline.
    The same holds for a red-before run: a new test that fails on the base
    only because its import is new has not shown the bug.
    """
    if res.get("passed"):
        return "pass"
    if res.get("timed_out"):
        return "timeout"
    return "interface" if _INTERFACE_RE.search(res.get("tail") or "") else "fail"


# --- Which files count as tests ---

MAX_FILES = 20
PER_FILE_TIMEOUT_S = 120
# A tree bigger than this is not copied twice for a label.
MAX_TREE_BYTES = 300 * 1024 * 1024

_SCRIPT_HARNESS_RE = re.compile(r"^scripts/(test|verify)_[^/]+\.py$")
_PYTEST_DIR_RE = re.compile(r"^tests/(?:.+/)?test_[^/]+\.py$")
_PYTEST_SUFFIX_RE = re.compile(r"(?:^|/)[^/]+_test\.py$")
# Test files in a language this cannot run. Only used to say "not supported"
# instead of "no new tests" when a Rust or C# build did add tests. "test" or
# "spec" has to be its own word in the path (a tests/ folder, test_x.c,
# x_test.go, x.spec.ts, FooTests.cs), so latest.c and inspect.ts are not tests.
_OTHER_TEST_RE = re.compile(
    r"(?:(?i:(?:^|/)(?:[^/]*[._-])?(?:tests?|specs?|__tests__)/(?:[^/]+/)*[^/]+)"
    r"|(?i:(?:^|/)(?:test|spec)s?[._-][^/]*)"
    r"|(?i:[._-](?:test|spec)s?)"
    r"|[a-z0-9](?:Tests?|Specs?))"
    r"\.(?:rs|cs|go|ts|tsx|js|jsx|mjs|java|kt|cpp|cc|c|h|hpp|rb|swift|gd|lua)$")

# Placeholders for the bot's own required settings, so a copy of this repo can
# import bot.config without the live .env. They also keep a harness that runs
# from a scratch copy off the real Discord token the bot's environment holds.
# Inert in any other repo.
_PLACEHOLDER_ENV = {
    "DISCORD_BOT_TOKEN": "test-proof-placeholder",
    "DISCORD_GUILD_ID": "1",
    "DISCORD_LOBBY_CHANNEL_ID": "1",
    "BOT_PATHS_DISABLED": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


def runner_kind(rel: str) -> str | None:
    """``script`` (run as a file), ``pytest``, or None if this is no test it runs."""
    if _SCRIPT_HARNESS_RE.match(rel):
        return "script"
    if _PYTEST_DIR_RE.match(rel) or _PYTEST_SUFFIX_RE.search(rel):
        return "pytest"
    return None


# --- Result ---

LABELS = ("weakened", "proven", "interface only", "unproven", "not supported")


@dataclass
class FileProof:
    path: str
    status: str  # "A" added, "M" modified
    after: dict | None = None
    before: dict | None = None
    old: dict | None = None
    skipped: bool = False

    def kind(self) -> str:
        """This file's own verdict, using the same names as the overall labels."""
        if self.skipped or self.after is None:
            return "not checked"
        after = classify(self.after)
        if after != "pass":
            return "broken"
        if self.old is not None and classify(self.old) == "fail":
            return "weakened"
        if self.before is None:
            return "not checked"
        before = classify(self.before)
        if before == "fail":
            return "proven"
        if before == "interface":
            return "interface only"
        if before == "pass":
            return "unproven"
        return "not checked"  # timed out before: no answer either way

    def row(self) -> dict:
        def brief(r: dict | None) -> dict | None:
            if r is None:
                return None
            return {"rc": r.get("rc"), "kind": classify(r), "secs": r.get("secs")}
        return {"path": self.path, "status": self.status, "verdict": self.kind(),
                "after": brief(self.after), "before": brief(self.before),
                "old": brief(self.old)}


@dataclass
class ProofResult:
    label: str | None = None  # one of LABELS, or None when it could not check
    reason: str = ""          # why it could not check, when label is None
    detail: str = ""          # the parenthesised part of the notice
    files: list[FileProof] = field(default_factory=list)
    base_sha: str = ""
    head_sha: str = ""
    dirty: bool = False
    tests_changed: bool = False
    secs: float = 0.0

    def notice(self) -> str:
        if self.label is None:
            return f"Proof: could not check ({self.reason})"
        return f"Proof: {self.label}" + (f" ({self.detail})" if self.detail else "")

    def record(self, **extra) -> dict:
        return {
            "ts": datetime.now(timezone.utc).isoformat(),
            **extra,
            "base_sha": self.base_sha, "head_sha": self.head_sha, "dirty": self.dirty,
            "label": self.label, "reason": self.reason, "detail": self.detail,
            "secs": round(self.secs, 1),
            "files": [f.row() for f in self.files],
        }


def append_record(path: Path | str, row: dict) -> None:
    """Append one line to the proof log. Losing a line costs a figure, never a chain."""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


# --- git ---

def _git(cwd: str | Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


def _git_bytes(cwd: str | Path, *args: str, timeout: int = 60) -> bytes | None:
    """Stdout of a git command, or None when it failed or could not run."""
    try:
        r = _git(cwd, *args, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _git_text(cwd: str | Path, *args: str, timeout: int = 60) -> str | None:
    out = _git_bytes(cwd, *args, timeout=timeout)
    return None if out is None else out.decode("utf-8", errors="replace")


def find_base(cwd: str, target: str | None) -> str | None:
    """Where the branch forked: merge-base with its target, master or main."""
    seen = []
    for cand in (target, "master", "main"):
        if not cand or cand in seen:
            continue
        seen.append(cand)
        out = _git_text(cwd, "merge-base", "HEAD", cand)
        if out and out.strip():
            return out.strip()
    return None


def changed_tests(cwd: str, base: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Test files the branch added or modified, committed or not, and other-language ones.

    Returns ``([(path, "A"|"M"), ...], [other_language_test_paths])``. A file
    tracked at the base counts as modified; anything else (including an
    untracked file) as added. Deleted tests are not run: there is nothing of
    the branch's to run.
    """
    diff = _git_text(cwd, "diff", "--name-status", "--no-renames", "--diff-filter=AM",
                     "-z", base) or ""
    parts = [p for p in diff.split("\0") if p]
    entries: dict[str, str] = {}
    for i in range(0, len(parts) - 1, 2):
        entries[parts[i + 1]] = "M" if parts[i] == "M" else "A"
    untracked = _git_text(cwd, "ls-files", "--others", "--exclude-standard", "-z") or ""
    for rel in untracked.split("\0"):
        if rel:
            entries.setdefault(rel, "A")
    tests = sorted((p, s) for p, s in entries.items()
                   if runner_kind(p) and (Path(cwd) / p).is_file())
    other = sorted(p for p in entries if not runner_kind(p) and _OTHER_TEST_RE.search(p))
    return tests, other


# --- Scratch trees ---

def _base_tree(cwd: str, base: str, dest: Path) -> str | None:
    """Extract the base commit into ``dest``. Returns an error, or None."""
    sizes = _git_text(cwd, "ls-tree", "-r", "-l", base) or ""
    total = 0
    for line in sizes.splitlines():
        try:
            size = line.split(None, 4)[3]
            total += int(size) if size.isdigit() else 0
        except IndexError:
            continue
    if total > MAX_TREE_BYTES:
        return "the tree is too large to copy"
    archive = None
    try:
        archive = subprocess.Popen(
            ["git", "archive", "--format=tar", base], cwd=cwd,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        tar = subprocess.run(
            ["tar", "-x", "-C", str(dest)], stdin=archive.stdout,
            capture_output=True, timeout=120,
        )
        if archive.stdout:
            archive.stdout.close()
        archive.wait(timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        if archive is not None and archive.poll() is None:
            archive.kill()  # tar gave up: do not leave git writing into a dead pipe
            archive.wait()
        return f"git archive failed: {type(exc).__name__}"
    if archive.returncode != 0 or tar.returncode != 0:
        return "git archive failed"
    return None


# A scratch folder this old was left by a proof that never reached its
# cleanup (the bot restarted mid-run). A live one is minutes old at most.
_SCRATCH_STALE_S = 24 * 3600


def _sweep_scratch(scratch: Path) -> None:
    """Remove leftover ``test-proof-*`` folders. Two whole trees each."""
    now = time.time()
    try:
        leftovers = list(scratch.glob("test-proof-*"))
    except OSError:
        return
    for d in leftovers:
        try:
            if d.is_dir() and not d.is_symlink() and now - d.stat().st_mtime > _SCRATCH_STALE_S:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            continue


def _branch_tree(cwd: str, dest: Path) -> str | None:
    """Copy the worktree's tracked and untracked (not ignored) files into ``dest``."""
    listing = _git_text(cwd, "ls-files", "-co", "--exclude-standard", "-z")
    if listing is None:
        return "git ls-files failed"
    src_root = Path(cwd)
    files = [r for r in dict.fromkeys(listing.split("\0")) if r]
    total = 0
    for rel in files:
        src = src_root / rel
        try:
            if src.is_symlink() or not src.is_file():
                continue
            total += src.stat().st_size
        except OSError:
            continue
    if total > MAX_TREE_BYTES:
        return "the tree is too large to copy"
    for rel in files:
        src = src_root / rel
        dst = dest / rel
        try:
            if src.is_symlink():
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(os.readlink(src), dst)
            elif src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            # A tracked path deleted in the worktree is simply not copied.
        except OSError:
            continue
    return None


# --- Running a test file ---

def _harness_launcher(tree: Path) -> tuple[str, dict] | None:
    """``(_LAUNCHER, PINNED_CONFIG)`` from the tree's ``scripts/run_harnesses.py``.

    Only this bot's own repo has that runner. Its harnesses are run the way
    the suite runs them, with the tree's own launcher and pins, so the proof
    and the suite cannot drift apart. Read with ``ast`` rather than imported:
    importing the runner would run its ``_bootstrap``. None when either
    literal is missing or not a literal.
    """
    runner = tree / "scripts" / "run_harnesses.py"
    if not (runner.is_file() and (tree / "bot" / "config.py").is_file()):
        return None
    found: dict[str, object] = {}
    try:
        mod = ast.parse(runner.read_text(encoding="utf-8"))
        for node in mod.body:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            else:
                continue
            for t in targets:
                if isinstance(t, ast.Name) and t.id in ("_LAUNCHER", "PINNED_CONFIG"):
                    found[t.id] = ast.literal_eval(value)
    except (OSError, SyntaxError, ValueError):
        return None
    launcher, pins = found.get("_LAUNCHER"), found.get("PINNED_CONFIG")
    if isinstance(launcher, str) and isinstance(pins, dict):
        return launcher, pins
    return None


def _test_env(tree: Path) -> dict:
    env = dict(os.environ)
    # PYTHONPATH is the tree itself, nothing inherited: an editable install of
    # the bot points at the live checkout, and an import that fell through to
    # it would test the live code instead of this tree's.
    env["PYTHONPATH"] = str(tree)
    env.pop("DATA_DIR", None)
    env.pop("VIRTUAL_ENV", None)
    env.update(_PLACEHOLDER_ENV)
    return env


def _command(python: str, tree: Path, rel: str) -> list[str]:
    kind = runner_kind(rel)
    if kind == "pytest":
        return [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", rel]
    found = _harness_launcher(tree)
    if found is not None:
        launcher, pins = found
        try:
            code = launcher.format(scripts=str(tree / "scripts"), root=str(tree),
                                   pins=pins, path=str(tree / rel))
            return [python, "-c", code]
        except (KeyError, IndexError, ValueError):
            pass  # a launcher with other placeholders: run the file plainly
    return [python, rel]


def _can_import(python: str, module: str) -> bool:
    try:
        return subprocess.run(
            [python, "-c", f"import {module}"], capture_output=True,
            stdin=subprocess.DEVNULL, timeout=60,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _run(cmd: list[str], tree: Path, timeout: float,
         wrap: Callable[[list[str]], list[str]] | None) -> dict:
    argv = wrap(cmd) if wrap else cmd
    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.Popen(
            argv, cwd=str(tree), env=_test_env(tree), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=(sys.platform != "win32"),
        )
    except OSError as exc:
        return {"rc": None, "passed": False, "secs": 0.0,
                "tail": f"could not start: {exc}"}
    try:
        out, _ = proc.communicate(timeout=max(timeout, 1.0))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            if sys.platform != "win32":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out = b""
    text = (out or b"").decode("utf-8", errors="replace")
    rc = None if timed_out else proc.returncode
    return {"rc": rc, "passed": rc == 0, "timed_out": timed_out,
            "secs": round(time.monotonic() - t0, 1), "tail": text[-1500:]}


# --- The proof ---

def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _verb(n: int, verb: str) -> str:
    """'1 of 2 tests fails', '2 of 2 tests fail'."""
    if n != 1:
        return verb
    return verb + ("es" if verb.endswith("s") else "s")


def _summarise(res: ProofResult, other: list[str], ran_out: int,
               notes: tuple[str, ...] = ()) -> None:
    """Set ``res.label`` and ``res.detail`` from the per-file kinds.

    ``notes`` are extra clauses for the tail (files left out before running).
    """
    files = res.files
    kinds = [f.kind() for f in files]
    checked = [k for k in kinds if k != "not checked"]
    clauses = ([f"{_plural(ran_out, 'file')} not checked, time ran out"] if ran_out else []) + list(notes)
    tail = "".join(f"; {c}" for c in clauses)
    if not files:
        if other:
            res.label = "not supported"
            res.detail = f"the changed tests are not Python: {other[0]}" + (
                f" and {len(other) - 1} more" if len(other) > 1 else "")
        else:
            res.label = "unproven"
            res.detail = "no new or changed tests"
        return
    if "weakened" in kinds:
        names = [f.path for f in files if f.kind() == "weakened"]
        res.label = "weakened"
        res.detail = (f"{names[0]} was edited and its old version fails on the new code"
                      + (f", {len(names) - 1} more like it" if len(names) > 1 else "") + tail)
        return
    n = len(files)
    proven = kinds.count("proven")
    if proven:
        res.label = "proven"
        res.detail = f"{proven} of {_plural(n, 'new or changed test')} {_verb(proven, 'fail')} without the change{tail}"
        return
    iface = kinds.count("interface only")
    if iface:
        res.label = "interface only"
        res.detail = (f"{iface} of {_plural(n, 'new or changed test')} {_verb(iface, 'fail')} "
                      f"without the change, but only on a missing import{tail}")
        return
    res.label = "unproven"
    if checked and all(k == "broken" for k in checked):
        res.detail = f"the new tests fail on the branch too{tail}"
    elif not checked:
        res.detail = f"no test could be checked{tail}"
    else:
        passing = kinds.count("unproven")
        res.detail = f"{passing} of {_plural(n, 'new or changed test')} {_verb(passing, 'pass')} without the change too{tail}"


def run_proof(
    cwd: str,
    *,
    target: str | None = None,
    python: str | None = None,
    wrap: Callable[[list[str]], list[str]] | None = None,
    scratch_root: str | Path | None = None,
    budget_s: float = 300.0,
    per_file_s: float = PER_FILE_TIMEOUT_S,
) -> ProofResult:
    """Label the branch in ``cwd``. Never raises, never writes into ``cwd``.

    ``python`` is the interpreter the tests run under (``find_python``),
    ``wrap`` puts each run in a cgroup scope, ``scratch_root`` is where the
    two copies go (keep it off a tmpfs: they are whole trees).
    """
    t0 = time.monotonic()
    res = ProofResult()
    try:
        _run_proof(res, cwd, target, python, wrap, scratch_root, budget_s, per_file_s)
    except Exception as exc:  # the never-raise contract
        res.label = None
        res.reason = f"{type(exc).__name__}: {exc}"[:200]
    res.secs = time.monotonic() - t0
    return res


def _run_proof(res: ProofResult, cwd: str, target, python, wrap, scratch_root,
               budget_s: float, per_file_s: float) -> None:
    head = _git_text(cwd, "rev-parse", "HEAD")
    if not head:
        res.reason = "not a git checkout with a commit"
        return
    res.head_sha = head.strip()
    base = find_base(cwd, target)
    if not base:
        res.reason = "no base branch to compare with"
        return
    res.base_sha = base
    status = _git_text(cwd, "status", "--porcelain")
    res.dirty = bool(status and status.strip())

    tests, other = changed_tests(cwd, base)
    res.tests_changed = bool(tests or other)
    notes: list[str] = []
    if not tests:
        _summarise(res, other, 0)
        return
    if not python or not Path(python).is_file():
        res.reason = "no Python interpreter found"
        return
    pytest_files = [t for t in tests if runner_kind(t[0]) == "pytest"]
    if pytest_files and not _can_import(python, "pytest"):
        # Run anyway and every pytest file "fails before" on No module named
        # pytest, which reads as interface only. Leave them out and say why.
        tests = [t for t in tests if runner_kind(t[0]) != "pytest"]
        if not tests:
            res.label = "not supported"
            res.detail = f"pytest is not installed for {python}"
            return
        notes.append(f"{_plural(len(pytest_files), 'pytest file')} skipped, pytest is not installed")
    # Capped after the pytest filter, so the cap is spent on files that can run.
    if len(tests) > MAX_FILES:
        notes.append(f"{_plural(len(tests) - MAX_FILES, 'more file')} over the {MAX_FILES}-file cap")
        tests = tests[:MAX_FILES]

    deadline = time.monotonic() + budget_s
    scratch = Path(scratch_root) if scratch_root else None
    if scratch:
        scratch.mkdir(parents=True, exist_ok=True)
        _sweep_scratch(scratch)
    work = Path(tempfile.mkdtemp(prefix="test-proof-", dir=str(scratch) if scratch else None))
    try:
        base_dir = work / "base"
        branch_dir = work / "branch"
        base_dir.mkdir()
        branch_dir.mkdir()
        err = _base_tree(cwd, base, base_dir) or _branch_tree(cwd, branch_dir)
        if err:
            res.reason = err
            return
        # The base tree gets the branch's tests; the branch tree is the branch.
        for rel, _ in tests:
            dst = base_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(cwd) / rel, dst)

        def left() -> float:
            return deadline - time.monotonic()

        ran_out = 0
        for rel, st in tests:
            fp = FileProof(path=rel, status=st)
            res.files.append(fp)
            if left() <= 1:
                fp.skipped = True
                ran_out += 1
                continue
            cmd_branch = _command(python, branch_dir, rel)
            fp.after = _run(cmd_branch, branch_dir, min(per_file_s, left()), wrap)
            if classify(fp.after) != "pass":
                continue  # broken on the branch: before and old cannot change that
            if left() <= 1:
                ran_out += 1
                continue
            fp.before = _run(_command(python, base_dir, rel), base_dir,
                             min(per_file_s, left()), wrap)
            if st == "M" and left() > 1:
                old_body = _git_bytes(cwd, "show", f"{base}:{rel}")
                if old_body is None:
                    continue  # no old version to run: the file is judged on before/after
                target_file = branch_dir / rel
                new_body = target_file.read_bytes()
                try:
                    target_file.write_bytes(old_body)
                    fp.old = _run(_command(python, branch_dir, rel), branch_dir,
                                  min(per_file_s, left()), wrap)
                finally:
                    target_file.write_bytes(new_body)
        _summarise(res, other, ran_out, tuple(notes))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def find_python(repo_path: str | None, install_root: str | Path | None = None) -> str | None:
    """The repo's own ``.venv`` python, else the bot install's, else ``python3``."""
    for base in (repo_path, install_root):
        if not base:
            continue
        for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
            p = Path(base) / rel
            if p.is_file():
                return str(p)
    return shutil.which("python3") or shutil.which("python")


def should_show(res: ProofResult, suite_configured: bool) -> bool:
    """Whether the notice line is worth a line in the thread.

    ``suite_configured``: the repo's test.json names a suite command (warn or
    block, either way). Shown then, or when the branch touched tests at all.
    A docs-only change in a repo with no suite gets no line: "unproven (no
    new or changed tests)" under every chain there would be noise. Outside
    git, or with no base to compare with, there is nothing to say unless a
    suite is configured and this is a real checkout.
    """
    if res.label is None and not res.base_sha:
        return suite_configured and bool(res.head_sha)
    return suite_configured or res.tests_changed
