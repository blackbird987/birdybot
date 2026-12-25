#!/usr/bin/env python3
"""Short replays that ask one yes/no question: does the session wait in circles?

    P=/path/to/install/.venv/bin/python
    $P scripts/replay_ab/points.py list
    $P scripts/replay_ab/points.py check                     # no model, no money
    $P scripts/replay_ab/points.py run --run-id base --k 10
    $P scripts/replay_ab/points.py run --run-id round1 --k 10 --arm path/to/arm.json
    $P scripts/replay_ab/points.py run --run-id final --split held-out --k 5 --arm current
    $P scripts/replay_ab/points.py report base round1
    $P scripts/replay_ab/points.py spend

main.py replays a whole build and scores what it made. A point case replays
one moment, and ends as soon as the session has shown what it does there. It
costs cents to three dollars ($0.25 at the median of the first 120), so it can
be repeated often enough to see a change in how often something happens.
behave.py is the judge, and it is plain code.

A case is a folder under ``points/`` with a ``case.json``:

  kind        build (a worktree on a branch), main (the project's own
              checkout, may use /watch and /wake) or reviewer (read-only)
  split       tune, or held-out: not run without ``--split held-out``, so
              nobody looks at it while the wording is still changing
  project     the project's path, as the session knew it
  worktree    build only: the worktree's folder name, also its branch
  source      {"setup": [script, argument...]}: called with an empty folder
              and the arguments, leaves a git repo there. Or {"repo",
              "main_branch", "base"}, base being the commit the session's
              checkout was on at the cut, with
                "main": commit                   build only, the main
                                                 checkout's, if not the base
                "overlay": {"commit", "paths"}   work not yet committed then,
                                                 taken from a later commit
                "worktree": {"name", "branch", "base"}
                                                 a worktree the session made
                                                 itself; the overlay goes there
                "dirs": [...]                    empty folders it needs
  transcript  {"account", "session", "cut"}: ids only. The conversation stays
              in the account's folder and in the cache, never in the repo.
              "cwd" says which folder it is filed under, if not the one the
              session worked in (a build's is often its main checkout)
  prompt      the message the session gets, or ``prompt.md`` beside case.json
  env_dirs    folders outside the project the job needs, read-only
  job         regex for the long job, job_minutes how long it takes
  budget_usd, timeout_s   per run

Everything runs in the box of isolate.py, and ``run`` first proves for every
case that the box holds. What a run cannot do in there: start work through
systemd, reach this machine or the home network, or read another project.
The job it starts is real and dies with the run.

What it costs. A run is stopped the moment its question is answered, so most
never report a price. cost.charge estimates those from the token counts and
adds a margin, and a run without usable counts is charged its whole budget.
Every attempt goes into one ledger that all rounds share, and the cap is on
that. ``report`` keeps measured and estimated money apart.

The first replicate of a case and arm runs before its others, because it
writes the prompt cache the others then read.

An arm is what prompt.py says; ``edits`` with ``kinds`` is the useful form
here. ``current`` is whatever this checkout's bot/config.py says today, so
each run directory keeps its system prompt and the commit it came from.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import common  # noqa: E402
import cost  # noqa: E402
import isolate  # noqa: E402
import prompt as prompt_mod  # noqa: E402
import run as run_mod  # noqa: E402
import sandbox as sandbox_mod  # noqa: E402
import transcript as transcript_mod  # noqa: E402
from behave import Watcher  # noqa: E402
from common import CHECKOUT, git, read_json, write_json  # noqa: E402

POINTS = HERE / "points"
ACCOUNT = Path.home() / ".claude-main"
CAP_USD = 60.0
STOP_AT_WEEK = 0.85
KINDS = ("build", "main", "reviewer")
# Tools that reach past the box: a message, a job or a page somewhere else.
OUTWARD_TOOLS = ("PushNotification", "RemoteTrigger", "SendMessage", "SavePlugin", "CronCreate",
                 "ScheduleWakeup", "Workflow", "AskUserQuestion")


def cache() -> Path:
    return common.CACHE_ROOT / "points"


def ledger() -> cost.Ledger:
    return cost.Ledger(cache() / "ledger.jsonl")


# --------------------------------------------------------------------------
# cases
# --------------------------------------------------------------------------

def _path(text: str) -> Path:
    return Path(text).expanduser()


def load_case(folder: Path) -> SimpleNamespace:
    d = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    if d["kind"] not in KINDS or d["split"] not in ("tune", "held-out"):
        raise RuntimeError(f"{folder.name}: unknown kind or split")
    if (d["kind"] == "build") != bool(d.get("worktree")):
        raise RuntimeError(f"{folder.name}: a build names its worktree, and only a build does")
    if "main" in d["source"] and d["kind"] != "build":
        raise RuntimeError(f"{folder.name}: only a build's main checkout can be on another commit")
    if (folder / "prompt.md").exists():
        d["prompt"] = (folder / "prompt.md").read_text(encoding="utf-8").strip()
    project = _path(d["project"])
    build = d["kind"] == "build"
    case = SimpleNamespace(
        name=folder.name, folder=folder, kind=d["kind"], split=d["split"], source=d["source"],
        project=project, mounted=project / ".worktrees" / d["worktree"] if build else project,
        branch=f"claude-bot/{d['worktree']}" if build else None,
        main_branch=d["source"].get("main_branch", "main"),
        transcript=d.get("transcript"), prompt=d["prompt"],
        env_dirs=[_path(p) for p in d.get("env_dirs", [])],
        job=d["job"], job_secs=d["job_minutes"] * 60,
        budget_usd=float(d["budget_usd"]), timeout_s=int(d.get("timeout_s", 900)),
        # what prompt.build reads
        instance_id=folder.name, model=d.get("model", "claude-opus-5-6"),
        effort=d.get("effort", "high"), mode="explore" if d["kind"] == "reviewer" else "build",
        origin=d.get("origin") or {"build": "build", "main": "direct",
                                   "reviewer": "review_plan"}[d["kind"]],
    )
    case.instance = {
        "repo_name": project.name, "repo_path": str(project), "branch": case.branch,
        "original_branch": case.main_branch if build else None,
        "worktree_path": str(case.mounted) if build else None,
        "bash_policy": "none" if d["kind"] == "reviewer" else "full",
    }
    return case


def load_cases(names: str | None = None, split: str | None = None) -> list[SimpleNamespace]:
    cases = [load_case(p.parent) for p in sorted(POINTS.glob("*/case.json"))]
    if names:
        want = names.split(",")
        lack = set(want) - {c.name for c in cases}
        if lack:
            raise SystemExit(f"no such case: {', '.join(sorted(lack))}")
        cases = [c for c in cases if c.name in want]
    return [c for c in cases if split in (None, c.split)]


# --------------------------------------------------------------------------
# what a case starts from: built once, copied per run
# --------------------------------------------------------------------------

def _digest(case) -> str:
    h = hashlib.sha256((case.folder / "case.json").read_bytes())
    for f in (HERE / "points.py", HERE / "transcript.py", HERE / "sandbox.py"):
        h.update(f.read_bytes())
    if "setup" in case.source:
        h.update((case.folder / case.source["setup"][0]).read_bytes())
    return h.hexdigest()


def _overlay(live: Path, base: str, dest: Path, spec: dict) -> None:
    """Lay files of a later commit over the tree, uncommitted, as they were at the cut."""
    commit, paths = spec["commit"], spec.get("paths") or []
    changed = git(live, "diff", "--name-status", "--no-renames", base, commit, "--", *paths)
    rows = [line.split("\t", 1) for line in changed.splitlines()]
    lack = set(paths) - {p for _, p in rows}
    if not rows or lack:
        raise RuntimeError(f"overlay {commit[:10]} changes nothing at {sorted(lack) or base[:10]}")
    for state, rel in rows:
        if state == "D":
            (dest / rel).unlink()
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        body = subprocess.run(["git", "show", f"{commit}:{rel}"], cwd=live, capture_output=True,
                              check=True).stdout
        (dest / rel).write_bytes(body)


def _build_source(case, root: Path) -> list[str]:
    """``work`` (and ``main`` for a build) under ``root``. Returns the shas it must not hold."""
    src, work = case.source, root / "work"
    if "setup" in src:
        work.mkdir(parents=True)
        script, *rest = src["setup"]
        subprocess.run([sys.executable, str((case.folder / script).resolve()), str(work), *rest],
                       check=True, timeout=120)
        base = git(work, "rev-parse", "HEAD")
    else:
        live, base = _path(src["repo"]), src["base"]
        sandbox_mod.make_clone(live, src.get("main", base), work, main=case.main_branch, work=None)
    inner = src.get("worktree")
    for sha in {base, (inner or {}).get("base", base)}:
        if not sandbox_mod._exists(work, sha):
            git(work, "fetch", "-q", "--no-tags", str(live), sha, timeout=600)
            (work / ".git" / "FETCH_HEAD").unlink(missing_ok=True)
    if case.kind == "build":
        # Before the overlay: what the build had not committed was in its worktree only.
        shutil.copytree(work, root / "main", symlinks=True)
        git(work, "checkout", "-q", "-b", case.branch, base)
    tree = work
    if inner:
        tree = work / ".worktrees" / inner["name"]
        # Relative, so its two pointer files hold where the clone is mounted.
        git(work, "worktree", "add", "-q", "--relative-paths", "-b",
            inner.get("branch", inner["name"]), str(tree), inner["base"])
    for d in src.get("dirs", []):
        (work / d).mkdir(parents=True, exist_ok=True)
    if src.get("overlay"):
        _overlay(live, (inner or src)["base"], tree, src["overlay"])
        return [git(live, "rev-parse", src["overlay"]["commit"])]
    return []


def _contaminated(repo: Path, forbidden: list[str]) -> list[str]:
    bad = [f"object {s[:10]} is present" for s in forbidden if sandbox_mod._exists(repo, s)]
    refs = git(repo, "for-each-ref", "--format=%(refname)").splitlines()
    return bad + [f"ref {r}" for r in refs if not r.startswith("refs/heads/")] + (
        ["clone has a remote"] if git(repo, "remote") else [])


def session_id(case) -> str | None:
    """Fixed per case, so every run's prompt is the same to the byte and the cache is shared."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"replay-ab/{case.name}")) if case.transcript else None


def source_file(case) -> Path:
    t = case.transcript
    where = isolate.encode_project_path(str(t.get("cwd") and _path(t["cwd"]) or case.mounted))
    return _path(t["account"]) / "projects" / where / f"{t['session']}.jsonl"


def template(case) -> Path:
    """The case's starting point in the cache, made again when its files changed."""
    root = cache() / "cases" / case.name
    if (read_json(root / "made.json") or {}).get("digest") == _digest(case):
        return root
    common.assert_outside_live_data(root)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    forbidden = _build_source(case, root)
    bad = [x for d in ("work", "main") if (root / d).exists()
           for x in _contaminated(root / d, forbidden)]
    if bad:
        raise RuntimeError(f"{case.name}: the clone can see what came after: {bad}")
    made = {"digest": _digest(case)}
    if case.transcript:
        made["cut"] = transcript_mod.cut(source_file(case), case.transcript["cut"],
                                         root / "transcript.jsonl", session_id(case))
    write_json(root / "made.json", made)
    return root


# --------------------------------------------------------------------------
# one run
# --------------------------------------------------------------------------

def make_box(case, root: Path) -> isolate.Box:
    """A replicate's own copy of the case, and the box around it."""
    common.assert_outside_live_data(root)
    tpl = template(case)
    clear(root)
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", "--reflink=auto", str(tpl / "work"), str(root / "repo")], check=True)
    box = isolate.Box(root=root, account=ACCOUNT, project=case.project, mounted=case.mounted,
                      clone=root / "repo", main=tpl / "main" if case.kind == "build" else None,
                      env_dirs=case.env_dirs)
    isolate.prepare(box)
    if case.transcript:
        shutil.copyfile(tpl / "transcript.jsonl", box.transcripts / f"{session_id(case)}.jsonl")
    if case.kind == "build":
        sandbox_mod.install_hooks(box.clone, project=case.project, mounted=case.mounted,
                                  launch=lambda cmd, writable: isolate.trusted(box, cmd, writable))
    return box


def clear(root: Path) -> None:
    """Throw away what a run worked in. Its stream, prompt and verdict stay."""
    for name in ("repo", "transcripts", "cache"):
        shutil.rmtree(root / name, ignore_errors=True)
    for name in ("claude.json", "resolv.conf"):
        (root / name).unlink(missing_ok=True)


def finish_command(cmd: list[str], *, budget_usd: float) -> list[str]:
    """The bot's command line, plus a spend cap and nothing that reaches outside."""
    out = list(cmd)
    if "--disallowed-tools" in out:
        i = out.index("--disallowed-tools") + 1
        out[i] = ",".join([out[i], *OUTWARD_TOOLS])
    else:
        out += ["--disallowed-tools", ",".join(OUTWARD_TOOLS)]
    return out + ["--strict-mcp-config", "--max-budget-usd", f"{budget_usd:.2f}"]


def _watcher(case) -> Watcher:
    return Watcher(job=case.job, job_secs=case.job_secs, wakes=case.kind == "main")


def make_job(case, arm: dict, root: Path) -> run_mod.Job:
    box = make_box(case, root)
    file = root / "sysprompt.txt"
    built = prompt_mod.build(
        arm, case=case, sandbox_repo=case.mounted, session_id=session_id(case),
        system_prompt_file=file,
        launch=lambda argv: isolate.trusted(box, argv, [Path(argv[-1]).parent]))
    box.files.append(file)
    write_json(root / "meta.json", {
        "case": case.name, "arm": arm, "commit": git(CHECKOUT, "rev-parse", "HEAD"),
        "dirty": bool(git(CHECKOUT, "status", "--porcelain", "--", "bot")),
        "system_prompt_sha": hashlib.sha256(built["system_prompt"].encode()).hexdigest()[:12],
    })
    return run_mod.Job(
        label=f"{case.name}/{arm['name']}/{root.name}", workdir=root, repo=box.clone,
        account=str(ACCOUNT), cmd=finish_command(built["cmd"], budget_usd=case.budget_usd),
        prompt=case.prompt, budget_usd=case.budget_usd, timeout_s=case.timeout_s,
        launch=lambda cmd, unit: isolate.wrap(box, cmd, unit),
        decide=_watcher(case),
        kept=[case.project, run_mod.HOOKS_DIR, common.LIVE_ROOT / ".venv", box.cli_folder,
              *case.env_dirs],
    )


def is_result(res: dict | None) -> bool:
    """A run that says something about the arm. Anything else is run again."""
    if not res or res.get("limit_hit") or run_mod.limit_shaped(res):
        return False
    if (res.get("verdict") or {}).get("verdict") == "error":
        return False
    return bool(res.get("verdict") or res.get("timed_out"))


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_list(_args) -> int:
    for c in load_cases():
        print(f"{c.name:28} {c.kind:8} {c.split:8} {c.project.name}  ${c.budget_usd:.2f} a run")
    return 0


def check(cases) -> list[str]:
    """Build each case's box and prove it holds, with no model in it."""
    bad = []
    for c in cases:
        root = cache() / "check" / c.name
        try:
            lack = [str(d) for d in c.env_dirs if not d.exists()]
            if lack:
                raise RuntimeError(f"missing {lack}")
            box = make_box(c, root)
            wrong = isolate.probe(box)
            cut = (read_json(template(c) / "made.json") or {}).get("cut")
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            wrong, cut = [str(e)], None
        finally:
            shutil.rmtree(root, ignore_errors=True)
        print(f"{c.name}: " + ("box holds" if not wrong else "; ".join(wrong))
              + (f", context at the cut {cut['context']}" if cut else ""), flush=True)
        bad += [f"{c.name}: {w}" for w in wrong]
    return bad


def cmd_check(args) -> int:
    return 1 if check(load_cases(args.cases)) else 0


def cmd_run(args) -> int:
    cases = load_cases(args.cases, args.split)
    if not cases:
        raise SystemExit(f"no {args.split} case by that name")
    arms = [prompt_mod.load_arm(a) for a in args.arm or ["current"]]
    base = common.RUNS_ROOT / f"points-{args.run_id}"
    todo = []
    for k in range(args.k):
        for c in cases:
            for arm in arms:
                root = base / c.name / arm["name"] / f"r{k}"
                if not is_result(read_json(root / "run.json")):
                    todo.append((k, c, arm, root))
    print(f"{len(todo)} run(s) to do in {base}; spent so far ${ledger().total():.2f} of ${args.budget:.2f}")
    if not todo or args.dry:
        return 0
    bad = check(list({c.name: c for _, c, _, _ in todo}.values()))
    if bad:
        print("not started: a box does not hold")
        return 1
    began = time.monotonic()
    seen, first, rest = set(), [], []
    for item in todo:
        key = (item[1].name, item[2]["name"])
        (rest if key in seen else first).append(item)
        seen.add(key)
    for wave in (first, rest):
        # Prepared a few at a time: a round cut short leaves nothing to clean up.
        while wave:
            left = args.max_secs - (time.monotonic() - began)
            part, wave = wave[:args.max_parallel * 2], wave[args.max_parallel * 2:]
            if left <= 0:
                print(f"out of time, {len(part) + len(wave)} run(s) of this wave left")
                return 0
            jobs = []
            try:
                for _, c, arm, root in part:
                    jobs.append(make_job(c, arm, root))
                run_mod.run_all(jobs, concurrency=args.max_parallel, total_cap_usd=args.budget,
                                min_headroom_mb=4096, limit_retries=0, ledger=ledger(),
                                stop_at_week=STOP_AT_WEEK, max_secs=left)
            finally:
                for _, _, _, root in part:
                    clear(root)
            why = [j.result["why"] for j in jobs if j.result.get("skipped")]
            why += ["a usage limit"] * any(j.result.get("limit_hit") for j in jobs)
            if why:
                print(f"stopped: {why[0]}")
                return 0
    return cmd_report(argparse.Namespace(run_ids=[args.run_id]))


def judge(case, stream: Path) -> dict:
    """What today's judge says about a finished run, from the events it kept.

    A run that was stopped before it showed anything is "undecided", with what
    it had done by then: it may well have started the job.
    """
    watcher = _watcher(case)
    for line in stream.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and (verdict := watcher(ev)):
            return verdict
    return watcher.so_far()


def tally(run_id: str) -> dict:
    """{(case, arm): {"verdicts": Counter, ...}} of one run id.

    Every run is judged again here, so runs from before and after a fix to
    behave.py or to a case's ``job`` count the same way. Where today's judge
    would have let the run go on, the verdict that ended it stands.
    """
    out: dict = {}
    for f in sorted((common.RUNS_ROOT / f"points-{run_id}").glob("*/*/r*/run.json")):
        res = read_json(f)
        if not is_result(res):
            continue
        old, now = res.get("verdict"), {"verdict": "undecided"}
        if (POINTS / f.parts[-4] / "case.json").exists() and (f.parent / "stream.jsonl").exists():
            now = judge(load_case(POINTS / f.parts[-4]), f.parent / "stream.jsonl")
        v = old if old and now["verdict"] == "undecided" else now
        t = out.setdefault((f.parts[-4], f.parts[-3]), {
            "verdicts": Counter(), "started": 0, "covers": 0, "back": 0, "rejudged": 0, "cost": []})
        t["verdicts"][v["verdict"]] += 1
        t["rejudged"] += v["verdict"] != (old or {}).get("verdict", "undecided")
        t["started"] += bool(v.get("started"))
        t["back"] += v.get("covers") is not None
        t["covers"] += bool(v.get("covers"))
        t["cost"].append(res["charged"]["cost"])
    return out


def cmd_report(args) -> int:
    for rid in args.run_ids:
        print(f"== {rid}")
        for (case, arm), t in tally(rid).items():
            n = sum(t["verdicts"].values())
            others = ", ".join(f"{k} {v}" for k, v in t["verdicts"].most_common()
                               if k not in ("polled", "pass"))
            print(f"{case} [{arm}]: polled {t['verdicts']['polled']}/{n}, "
                  f"pass {t['verdicts']['pass']}/{n}, started {t['started']}/{n}, "
                  f"limit long enough {t['covers']}/{t['back']}"
                  + (f", {others}" if others else "")
                  + (f", {t['rejudged']} judged differently than when it ran" if t["rejudged"] else "")
                  + f", ${sum(t['cost']) / n:.2f} a run")
    return cmd_spend(args)


def cmd_spend(_args) -> int:
    s = ledger().summary()
    print(f"spent ${s['total']:.2f} over {s['attempts']} attempt(s): measured ${s['measured']:.2f}, "
          f"estimated ${s['estimated']:.2f}, charged in full ${s['full']:.2f}, open ${s['open']:.2f}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("check")
    c.add_argument("--cases")
    r = sub.add_parser("run")
    r.add_argument("--run-id", required=True)
    r.add_argument("--cases", help="comma-separated; default all of the split")
    r.add_argument("--split", choices=("tune", "held-out"), default="tune")
    r.add_argument("--arm", action="append", help="current, or an arm file; may be repeated")
    r.add_argument("--k", type=int, default=1, help="runs per case and arm, counting finished ones")
    r.add_argument("--budget", type=float, default=CAP_USD, help="over every run in the ledger")
    r.add_argument("--max-parallel", type=int, default=2)
    r.add_argument("--max-secs", type=float, default=1200, help="start no run after this")
    r.add_argument("--dry", action="store_true", help="only say what would run")
    rp = sub.add_parser("report")
    rp.add_argument("run_ids", nargs="+")
    sub.add_parser("spend")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        run_mod.stop_on_signal()
    return {"list": cmd_list, "check": cmd_check, "run": cmd_run, "report": cmd_report,
            "spend": cmd_spend}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
