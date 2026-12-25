"""The system prompt and CLI command line for one arm, built by the bot's own code.

A replay is only a fair test of a prompt change if everything that is not
the change is what the bot would really have sent. So this does not copy the
prompt text: it calls the real ``PromptMixin._build_system_prompt`` and the
real ``_ClaudeProvider.build_command`` on a stand-in ``Instance`` pointing at
the sandbox, and an arm differs only in what it overrides on ``bot.config``
before the call.

Both run in a child process (``--child``) with a scratch cwd and
``BOT_PATHS_DISABLED=1``. ``bot.config`` loads the live ``.env``, creates
``DATA_DIR`` relative to the cwd and, through ``bot.paths``, writes a marker
under the install's ``data/``; in this process any of that would land in the
live bot's tree.

Two blocks are removed from every arm, because both leak the future:

  * Recent Sessions lists finished sessions, including the one being replayed
    and its summary of what it built.
  * Recent master activity is computed from git. The build prompt already
    carries the snapshot that was true at the time, verbatim, and a fresh one
    would be computed against the sandbox and read differently.

Sibling sessions are never passed (``sibling_context=None``), and neither is
the bot's own store, so the repo catalogue and the names of stored keys are
missing from every arm alike.

A whole-build case is always a build of the bot. A point case (points.py)
says for itself what kind of session it is, through ``case.instance``: its
branch or the lack of one, its project, origin and Bash policy. The prompt
depends on all of them. A main-checkout session without a branch is the only
one told about /watch and /wake, and a reviewer has no Bash.

An arm is a dict:

  name            label used in the run directory and the report
  model, effort   CLI flags; default to what the original run used
  drop_blocks     ``bot.config`` attribute names set to "" before building
  replace_blocks  {attribute: path to a text file holding its new value}
  config          {attribute: value} set verbatim (numbers, flags)
  edits           [{"old", "new", "kinds"}] on the finished system prompt, for
                  a few sentences inside a large block. ``old`` must be there
                  exactly once. ``kinds`` limits an edit to those session
                  kinds, for text the others never see
  files           {repo-relative path: source file} overlaid on the clone as
                  a setup commit, e.g. a trimmed ``CLAUDE.md``
"""

from __future__ import annotations

import errno
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[1]

ALWAYS_DROPPED_MARKERS = ("--- Recent Sessions", "--- Sibling Sessions", "--- Recent master activity")


def load_arm(spec: str | dict | None) -> dict:
    """An arm from a dict, a JSON file path, or the name ``current``."""
    if spec is None or spec == "current":
        return {"name": "current"}
    if isinstance(spec, dict):
        arm = dict(spec)
    else:
        path = Path(spec)
        arm = json.loads(path.read_text(encoding="utf-8"))
        base = path.parent
        # Relative file references in an arm file are relative to that file.
        for key in ("replace_blocks", "files"):
            arm[key] = {k: str((base / v).resolve()) for k, v in (arm.get(key) or {}).items()}
        arm.setdefault("name", path.stem)
    arm.setdefault("name", "arm")
    # The name becomes a path segment of the clone; see sandbox.check_clone_path.
    arm["name"] = re.sub(r"[^A-Za-z0-9.-]+", "-", str(arm["name"])).strip("-") or "arm"
    return arm


def apply_edits(system_prompt: str, edits: list[dict], kind: str | None) -> str:
    for e in edits:
        if e.get("kinds") and kind not in e["kinds"]:
            continue
        n = system_prompt.count(e["old"])
        if n != 1:
            raise RuntimeError(f"arm edit found {n} times, must be once: {e['old'][:80]!r}")
        system_prompt = system_prompt.replace(e["old"], e["new"])
    return system_prompt


def run_child(args: list[str], *, scratch: Path, launch=None) -> None:
    """This file as a child with a scratch cwd. ``launch(argv)`` may box it in."""
    cmd = [_python(), str(Path(__file__).resolve()), *args]
    proc = subprocess.run(launch(cmd) if launch else cmd, cwd=scratch,
                          env={**os.environ, "BOT_PATHS_DISABLED": "1"},
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"prompt child failed ({proc.returncode}): {proc.stderr[-2000:]}")


def build(arm: dict, *, case, sandbox_repo: Path, session_id: str | None,
          system_prompt_file: Path, launch=None) -> dict:
    """Run the child and return {"system_prompt": str, "cmd": [...]}."""
    spec = {
        "arm": arm,
        "instance": {
            "id": f"replay-{case.instance_id}",
            "prompt": case.prompt,
            "repo_path": str(sandbox_repo),
            "session_id": session_id,
            "origin": case.origin or "build",
            "mode": case.mode or "build",
            "effort": arm.get("effort") or case.effort or "high",
            "model": arm.get("model") or case.model,
            **(getattr(case, "instance", None) or {}),
        },
        "system_prompt_file": str(system_prompt_file),
    }
    with tempfile.TemporaryDirectory(prefix="replay_ab_prompt_") as scratch:
        spec_path = Path(scratch) / "spec.json"
        out_path = Path(scratch) / "out.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run_child(["--child", str(spec_path), str(out_path)], scratch=Path(scratch), launch=launch)
        out = json.loads(out_path.read_text(encoding="utf-8"))
    out["system_prompt"] = apply_edits(out["system_prompt"], arm.get("edits") or [],
                                       getattr(case, "kind", None))
    system_prompt_file.write_text(out["system_prompt"], encoding="utf-8")
    return out


def _python() -> str:
    sys.path.insert(0, str(HERE))
    from common import venv_python
    return venv_python()


# --------------------------------------------------------------------------
# Child side. Everything below runs with cwd = scratch dir.
# --------------------------------------------------------------------------

def _child(spec_path: str, out_path: str) -> int:
    sys.path.insert(0, str(CHECKOUT))
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    arm = spec["arm"]

    from bot import config
    from bot.claude.provider import _CLAUDE
    from bot.claude.runner.prompt_build import PromptMixin
    from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType
    from bot.store import history as history_mod

    for name in arm.get("drop_blocks") or []:
        if not hasattr(config, name):
            raise SystemExit(f"arm drops unknown config block {name!r}")
        setattr(config, name, "")
    for name, path in (arm.get("replace_blocks") or {}).items():
        if not hasattr(config, name):
            raise SystemExit(f"arm replaces unknown config block {name!r}")
        setattr(config, name, Path(path).read_text(encoding="utf-8"))
    for name, value in (arm.get("config") or {}).items():
        if not hasattr(config, name):
            raise SystemExit(f"arm sets unknown config value {name!r}")
        setattr(config, name, value)

    history_mod.render_recent_block = lambda **_kw: ""

    class _Builder(PromptMixin):
        provider = _CLAUDE
        _store = None  # no repo settings here, and the machine link note reads it

        @staticmethod
        def _build_master_context_block(instance):  # noqa: ANN001, ANN205
            return ""

    i = spec["instance"]
    inst = Instance(
        id=i["id"], name=None, instance_type=InstanceType.TASK,
        prompt=i["prompt"], repo_name=i.get("repo_name", "bot"), repo_path=i["repo_path"],
        status=InstanceStatus.RUNNING, session_id=i["session_id"],
        mode=i["mode"], branch=i.get("branch", "replay"),
        original_branch=i.get("original_branch", "master"),
        worktree_path=i.get("worktree_path", i["repo_path"]), origin=InstanceOrigin(i["origin"]),
        effort=i["effort"], model=i["model"], bash_policy=i.get("bash_policy", "full"),
    )
    system_prompt = _Builder()._build_system_prompt(inst, context=None, sibling_context=None)
    cmd = _CLAUDE.build_command(
        inst, binary=config.CLAUDE_BINARY,
        system_prompt_file=spec["system_prompt_file"], system_prompt_inline=None,
        api_fallback=False, api_key_file=None,
    )
    Path(out_path).write_text(json.dumps({"system_prompt": system_prompt, "cmd": cmd}),
                              encoding="utf-8")
    return 0


def _install_hooks(repo_path: str, worktree: str) -> int:
    sys.path.insert(0, str(CHECKOUT))
    from bot.claude.runner.worktrees import WorktreeMixin
    try:
        WorktreeMixin._install_worktree_hook(repo_path, worktree)
    except OSError as e:
        # Its last step writes to the live repo, which is read-only in here.
        # sandbox.install_hooks checks that the settings were written.
        if e.errno != errno.EROFS:
            raise
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        sys.exit(_child(sys.argv[2], sys.argv[3]))
    if len(sys.argv) == 4 and sys.argv[1] == "--hooks":
        sys.exit(_install_hooks(sys.argv[2], sys.argv[3]))
    print("usage: prompt.py --child <spec.json> <out.json>  (internal)", file=sys.stderr)
    sys.exit(2)
