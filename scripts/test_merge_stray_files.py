#!/usr/bin/env python3
"""Harness for a merge that finds untracked files in its way.

Runs the real ``ClaudeRunner._merge_branch_sync`` on throwaway repos, with
``config.MERGE_ASIDE_DIR`` pointed at a temp folder. The promise under test:
the merge goes through, and no byte the user wrote is ever lost, whatever goes
wrong in between. Rules: docs/design/merge-stray-files.md.

Run: python scripts/test_merge_stray_files.py
Exit 0 = all pass.
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import config  # noqa: E402
from bot.claude.runner import MERGE_FAIL_STRAY_FILES, ClaudeRunner, stray_files  # noqa: E402
from bot.claude.types import Instance, InstanceStatus, InstanceType  # noqa: E402
from bot.engine import recap, resolver  # noqa: E402
from bot.platform.formatting import merge_failed_banner  # noqa: E402

FAILS: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


def git(cwd: str | Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, **config.NOWND)
    return r.stdout.strip()


class Case:
    """One temp repo, one build branch, one aside folder."""

    def __init__(self, sub: str = ""):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="stray-")))
        self.top = self.tmp / "repo"
        self.top.mkdir()
        git(self.top, "init", "-q", "-b", "master")
        git(self.top, "config", "user.email", "t@example.invalid")
        git(self.top, "config", "user.name", "T")
        self.write(self.top, "base.txt", "one\ntwo\nthree\n")
        if sub:
            self.write(self.top, f"{sub}/keep.txt", "keep\n")
        git(self.top, "add", "-A")
        git(self.top, "commit", "-qm", "base")
        self.wt = self.tmp / "wt"
        git(self.top, "worktree", "add", "-q", "-b", "claude-bot/t-1", str(self.wt))
        self.aside = self.tmp / "aside"
        self.runner = ClaudeRunner()
        self.inst = Instance(
            id="t-1", name=None, instance_type=InstanceType.TASK, prompt="",
            repo_name="r", repo_path=str(self.top / sub if sub else self.top),
            status=InstanceStatus.COMPLETED, mode="build", branch="claude-bot/t-1",
            original_branch="master", worktree_path=str(self.wt),
        )

    def __enter__(self) -> "Case":
        self._patch = mock.patch.object(config, "MERGE_ASIDE_DIR", self.aside)
        self._patch.start()
        return self

    def __exit__(self, *exc) -> None:
        self._patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def write(root: Path, name: str, body: str) -> Path:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def branch_files(self, files: dict[str, str]) -> None:
        for name, body in files.items():
            self.write(self.wt, name, body)
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-qm", "branch work")

    def stray(self, name: str, body: str) -> Path:
        return self.write(self.top, name, body)

    def merge(self) -> str:
        return self.runner._merge_branch_sync(self.inst)

    def copies(self) -> dict[str, Path]:
        """Every file under the aside folder, keyed by its path inside the merge's folder."""
        out = {}
        for root, dirs, files in os.walk(self.aside):
            for n in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
                p = Path(root, n)
                out["/".join(p.relative_to(self.aside).parts[2:])] = p
        return out

    @property
    def kind(self) -> str | None:
        return self.runner._last_merge_failure_kind.get("t-1")

    @property
    def note(self) -> str:
        return self.runner._last_merge_failure_note.get("t-1", "")

    def merging(self) -> bool:
        return (self.top / ".git" / "MERGE_HEAD").exists()


def landed(msg: str) -> bool:
    return msg.startswith("Merged into master")


def refused(msg: str) -> bool:
    return msg.startswith("Merge failed:")


def test_identical() -> None:
    with Case() as c:
        c.branch_files({"new.md": "same\n"})
        c.stray("new.md", "same\n")
        c.stray("mine.txt", "unrelated\n")
        msg = c.merge()
        check("an identical file: merged", landed(msg), msg)
        check("an identical file: no copy and no empty folder left",
              not c.copies() and not list(c.aside.rglob("*")), list(c.aside.rglob("*")))
        check("an identical file: named in the message", "new.md" in msg, msg)
        check("a landed merge leaves no failure kind or note", c.kind is None and not c.note)
        check("an unrelated untracked file is untouched",
              (c.top / "mine.txt").read_text() == "unrelated\n" and "mine.txt" not in msg)


def test_different() -> None:
    with Case() as c:
        c.branch_files({"new.md": "branch\n", "docs/deep/a.md": "branch a\n"})
        c.stray("new.md", "mine\n")
        c.stray("docs/deep/a.md", "mine a\n")
        msg = c.merge()
        got = c.copies()
        check("different files: merged", landed(msg), msg)
        check("different files: the branch's versions are in place",
              (c.top / "new.md").read_text() == "branch\n"
              and (c.top / "docs/deep/a.md").read_text() == "branch a\n")
        check("different files: the originals are in the folder, same layout",
              set(got) == {"new.md", "docs/deep/a.md"} and got["new.md"].read_text() == "mine\n"
              and got["docs/deep/a.md"].read_text() == "mine a\n", got)
        folder = next((c.aside / "r").iterdir())
        check("the folder is private", stat.S_IMODE(folder.stat().st_mode) == 0o700)
        check("the message names the files and the folder",
              str(folder) in msg and "new.md" in msg and "docs/deep/a.md" in msg, msg)
        problems, notes = recap.split_merge_notes([msg])
        line = next((n for n in notes if "Moved 2 untracked files" in n), "")
        check("the end card lists it as a note with the folder", str(folder) in line, notes)
        check("the end card does not list it as a problem",
              not any("untracked" in p for p in problems), problems)


def test_exec_bit() -> None:
    with Case() as c:
        c.branch_files({"run.sh": "echo\n"})
        c.stray("run.sh", "echo\n").chmod(0o755)
        msg = c.merge()
        check("same bytes, other exec bit: the copy is kept", landed(msg) and "run.sh" in c.copies(), msg)


def test_subdirectory_repo() -> None:
    with Case(sub="pkg") as c:
        c.branch_files({"pkg/in.md": "branch\n", "out.md": "branch\n"})
        c.stray("pkg/in.md", "mine\n")
        c.stray("out.md", "mine too\n")
        msg = c.merge()
        got = c.copies()
        check("a repo registered as a subfolder: merged, both kept",
              landed(msg) and set(got) == {"pkg/in.md", "out.md"}
              and got["out.md"].read_text() == "mine too\n", (msg, got))


def test_odd_names() -> None:
    names = ["with space.md", 'quo"te.md', "tab\there.md", "new\nline.md", "héé.md", "b`tick@x.md"]
    with Case() as c:
        c.branch_files({n: "branch\n" for n in names})
        for n in names:
            c.stray(n, f"mine {n}")
        msg = c.merge()
        got = c.copies()
        check("odd names: merged and every original kept", landed(msg) and set(got) == set(names)
              and all(got[n].read_text() == f"mine {n}" for n in got), (msg, sorted(got)))
        line = next((ln for ln in msg.splitlines() if "untracked" in ln), "")
        check("odd names: shown on one line, five and a count",
              "and 1 more" in line and "`" not in line and "\t" not in line, line)
    with Case() as c:
        raw = os.fsdecode(b"bad\xff.md")
        try:
            (c.wt / raw).write_text("branch\n")
        except OSError:
            print("SKIP  this filesystem refuses names that are not UTF-8")
            return
        git(c.wt, "add", "-A")
        git(c.wt, "commit", "-qm", "raw")
        (c.top / raw).write_text("mine\n")
        msg = c.merge()
        msg.encode("utf-8")  # raises on a surrogate
        check("a name that is not UTF-8: merged, kept, and the message can be sent",
              landed(msg) and raw in c.copies(), msg.encode("utf-8", "replace"))


def test_symlinks() -> None:
    with Case() as c:
        target = c.tmp / "target.txt"
        target.write_text("precious\n")
        c.branch_files({"link.md": "branch\n", "dangling.md": "branch\n", "d/n.md": "branch\n"})
        (c.top / "link.md").symlink_to(target)
        (c.top / "dangling.md").symlink_to(c.tmp / "nowhere")
        outside = c.tmp / "outside"
        outside.mkdir()
        (outside / "n.md").write_text("outside\n")
        (c.top / "d").symlink_to(outside)
        msg = c.merge()
        got = c.copies()
        check("symlinks: merged", landed(msg), msg)
        check("symlinks: moved as links", set(got) == {"link.md", "dangling.md", "d"}
              and all(p.is_symlink() for p in got.values()), got)
        check("symlinks: what they point at is untouched",
              target.read_text() == "precious\n" and (outside / "n.md").read_text() == "outside\n")
        check("symlinks: the branch's files are real", not (c.top / "d").is_symlink()
              and (c.top / "d/n.md").read_text() == "branch\n")


def test_file_against_folder() -> None:
    with Case() as c:
        c.branch_files({"d/n.md": "branch\n"})
        c.stray("d", "mine\n")
        msg = c.merge()
        check("a stray file where the branch has a folder: merged and kept",
              landed(msg) and c.copies()["d"].read_text() == "mine\n"
              and (c.top / "d/n.md").exists(), msg)
    with Case() as c:
        c.branch_files({"d": "branch\n"})
        c.stray("d/mine.md", "mine\n")
        msg = c.merge()
        check("a stray folder where the branch has a file: refused", refused(msg), msg)
        check("and untouched", (c.top / "d/mine.md").read_text() == "mine\n" and not c.copies())
        check("and has its own kind", c.kind == MERGE_FAIL_STRAY_FILES, c.kind)
        check("and the note names the repo, then the folder",
              0 < c.note.find(str(c.top)) < c.note.find(": d"), c.note)
        check("and the branch survives", bool(git(c.top, "branch", "--list", "claude-bot/t-1")))


def conflict_case(c: Case) -> None:
    """A branch with both a real conflict and a file that a stray one blocks."""
    c.branch_files({"base.txt": "one\nBRANCH\nthree\n", "new.md": "branch\n"})
    c.write(c.top, "base.txt", "one\nMASTER\nthree\n")
    git(c.top, "commit", "-qam", "master side")
    c.stray("new.md", "mine\n")


def test_conflict_after_move() -> None:
    with Case() as c:
        conflict_case(c)
        msg = c.merge()
        check("a conflict that shows after the move is auto-resolved",
              landed(msg) and "auto-resolved 1 conflict" in msg, msg)
        check("and the stray original is kept", c.copies()["new.md"].read_text() == "mine\n")
    with Case() as c:
        conflict_case(c)
        with mock.patch.object(c.runner, "_auto_resolve_merge_conflicts", return_value=-1):
            msg = c.merge()
        check("a real conflict after the move: refused", refused(msg), msg)
        check("the file is back with its own bytes", (c.top / "new.md").read_text() == "mine\n")
        check("no copy and no folder left", not c.copies() and not list(c.aside.rglob("*")))
        check("no merge in progress", not c.merging())
        check("the kind is the conflict's, not the stray file's", c.kind == "generic_failure", c.kind)
        check("the note and the message say it is back",
              "now back in" in c.note and c.note in msg, (c.note, msg))
        msg = c.merge()
        check("the branch is still usable: the next try lands", landed(msg), msg)
        check("and clears the note", not c.note)


def test_path_taken() -> None:
    with Case() as c:
        conflict_case(c)

        def meddle(*_a, **_k) -> int:
            # What another program could do while the file is away. The abort
            # removes the branch's file, so write after it.
            real = stray_files.StrayFiles.put_back

            def late(self):
                (c.top / "new.md").write_text("someone else\n")
                patcher.stop()
                real(self)

            patcher = mock.patch.object(stray_files.StrayFiles, "put_back", late)
            patcher.start()
            return -1

        with mock.patch.object(c.runner, "_auto_resolve_merge_conflicts", side_effect=meddle):
            msg = c.merge()
        got = c.copies()
        check("a path taken meanwhile is not overwritten",
              refused(msg) and (c.top / "new.md").read_text() == "someone else\n", msg)
        check("the original stays in the folder", got["new.md"].read_text() == "mine\n", got)
        folder = str(got["new.md"].parent)
        check("the note gives the folder before the name",
              0 < c.note.find(folder) < c.note.find("new.md"), c.note)
        check("the message gives it too", folder in msg, msg)


def test_move_fails_partway() -> None:
    with Case() as c:
        c.branch_files({"a.md": "branch\n", "b.md": "branch\n", "c.md": "branch\n"})
        for n in "abc":
            c.stray(f"{n}.md", f"mine {n}\n")
        real, seen = shutil.move, []

        def flaky(src, dst, *a, **k):
            seen.append(src)
            if len(seen) == 2:
                raise OSError("disk full")
            return real(src, dst, *a, **k)

        with mock.patch.object(stray_files.shutil, "move", flaky):
            msg = c.merge()
        check("a move that fails partway: refused, everything back",
              refused(msg) and all((c.top / f"{n}.md").read_text() == f"mine {n}\n" for n in "abc")
              and not c.copies(), msg)
        check("a move that fails partway: the stray kind", c.kind == MERGE_FAIL_STRAY_FILES, c.kind)


def test_copy_dies_halfway() -> None:
    """The folder on another disk: a move is then a copy, which can stop midway."""
    real = shutil.move

    def half_copy(_src, dst, **_k):
        Path(dst).write_text("mi")
        raise OSError("disk full")

    def other_disk(src, dst):
        with mock.patch.object(shutil.os, "rename", side_effect=OSError("cross-device")):
            return real(src, dst, copy_function=half_copy)

    with Case() as c:
        c.branch_files({"new.md": "branch\n"})
        c.stray("new.md", "mine\n")
        with mock.patch.object(stray_files.shutil, "move", other_disk):
            msg = c.merge()
        check("a copy that dies on the way out: the file never left, no half copy stays",
              refused(msg) and (c.top / "new.md").read_text() == "mine\n" and not c.copies(), msg)
        check("and the message does not claim otherwise",
              "could not be put back" not in msg and "every file is where it was" in msg, msg)
    with Case() as c:
        conflict_case(c)
        moves = iter([real, other_disk])
        with mock.patch.object(c.runner, "_auto_resolve_merge_conflicts", return_value=-1), \
                mock.patch.object(stray_files.shutil, "move", lambda s, d: next(moves)(s, d)):
            msg = c.merge()
        check("a copy that dies on the way back: no half file in the repo, the copy is whole",
              refused(msg) and not (c.top / "new.md").exists()
              and c.copies()["new.md"].read_text() == "mine\n", msg)
        check("and the message says where it is", "could not be put back" in msg, msg)


def test_git_advice_off() -> None:
    with Case() as c:
        git(c.top, "config", "advice.commitBeforeMerge", "false")
        c.branch_files({"a.md": "branch\n", "b.md": "branch\n"})
        c.stray("a.md", "mine a\n")
        c.stray("b.md", "mine b\n")
        msg = c.merge()
        check("git without its 'Please move' line: merged, both kept",
              landed(msg) and set(c.copies()) == {"a.md", "b.md"}, msg)


def test_unexpected_exception() -> None:
    with Case() as c:
        c.branch_files({"new.md": "branch\n"})
        c.stray("new.md", "mine\n")
        real, calls = c.runner._try_merge, []

        def boom(*a):
            calls.append(1)
            if len(calls) == 2:
                # A merge that got as far as MERGE_HEAD, then the bot raised.
                git(c.top, "merge", "--no-ff", "--no-commit", "claude-bot/t-1")
                raise RuntimeError("boom")
            return real(*a)

        raised = False
        with mock.patch.object(c.runner, "_try_merge", boom):
            try:
                c.merge()
            except RuntimeError:
                raised = True
        check("an unexpected exception still surfaces", raised)
        check("and the merge is aborted before the file goes back",
              not c.merging() and (c.top / "new.md").read_text() == "mine\n" and not c.copies(),
              c.copies())
        check("and the note is set", "now back in" in c.note, c.note)


def test_folder_inside_repo() -> None:
    with Case() as c:
        c.branch_files({"new.md": "branch\n"})
        c.stray("new.md", "mine\n")
        with mock.patch.object(config, "MERGE_ASIDE_DIR", c.top / "aside"):
            msg = c.merge()
        check("a folder inside the repo itself is refused, nothing moved",
              refused(msg) and (c.top / "new.md").read_text() == "mine\n"
              and not (c.top / "aside").exists(), msg)


def test_name_checks() -> None:
    with Case() as c:
        s = stray_files.StrayFiles(str(c.top), "r", "t-1")
        outside = c.tmp / "o"
        outside.mkdir()
        (outside / "f").write_text("x")
        (c.top / "ln").symlink_to(outside)
        (c.top / "dir").mkdir()
        c.stray("ok.md", "x")
        for name, why in (("../o/f", "climbs out"), (str(outside / "f"), "is absolute"),
                          ("ln/f", "is under a symlink"), ("dir", "is a folder"),
                          ("base.txt", "is tracked"), ("gone.md", "does not exist")):
            detail = f"error: {stray_files._FILES_HEADER}\n\tok.md\n\t{name}\nPlease move\nAborting"
            check(f"one name that {why} means nothing is moved",
                  s.move_aside(detail) is False and (c.top / "ok.md").exists() and not c.copies())


def test_with_tracked_changes() -> None:
    with Case() as c:
        c.branch_files({"new.md": "branch\n"})
        c.stray("new.md", "mine\n")
        c.write(c.top, "base.txt", "my edit\n")
        msg = c.merge()
        check("uncommitted changes are stashed and restored in the same merge",
              landed(msg) and (c.top / "base.txt").read_text() == "my edit\n"
              and not git(c.top, "stash", "list") and c.copies()["new.md"].read_text() == "mine\n", msg)


def test_banner_and_resolver() -> None:
    banner = merge_failed_banner(MERGE_FAIL_STRAY_FILES)
    check("the banner says what to do and does not offer the resolver",
          "Move or rename" in banner and "Try Merge Again" in banner and "Resolve" not in banner, banner)
    sent: list[str] = []

    async def send_text(_channel, text, **_kw):
        sent.append(text)

    inst = SimpleNamespace(id="t-1", branch="b", worktree_path="/nonexistent")
    ctx = SimpleNamespace(
        channel_id="c", messenger=SimpleNamespace(send_text=send_text),
        store=SimpleNamespace(get_instance=lambda _i: inst,
                              get_pending_merge=lambda _i: {"failure_kind": MERGE_FAIL_STRAY_FILES}),
    )  # no runner: getting past the refusal would raise
    asyncio.run(resolver._on_resolve_merge(ctx, "t-1", None))
    check("the resolver refuses this kind", len(sent) == 1 and "isn't a merge conflict" in sent[0], sent)


def main() -> int:
    test_identical()
    test_different()
    test_exec_bit()
    test_subdirectory_repo()
    test_odd_names()
    test_symlinks()
    test_file_against_folder()
    test_conflict_after_move()
    test_path_taken()
    test_move_fails_partway()
    test_copy_dies_halfway()
    test_git_advice_off()
    test_unexpected_exception()
    test_folder_inside_repo()
    test_name_checks()
    test_with_tracked_changes()
    test_banner_and_resolver()
    print()
    print(f"{len(FAILS)} failure(s)" if FAILS else "All checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
