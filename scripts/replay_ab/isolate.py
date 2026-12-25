"""The sandbox a point case runs in. Nothing real can be touched from inside.

A point case (points.py) replays a moment from another project, and its
transcript is full of that project's absolute paths. The whole-build sandbox
in run.py is made for the bot's own repo and leaves the rest of the disk
writable, so it will not do here. This one is built the other way round:
nothing is reachable except what is listed.

  disk       an empty root with the folders in ``SYSTEM`` in it, read-only. Not
             the real root with holes: that left the hourly snapshots in
             ``/home/.snapshots`` readable, and two sessions found the hidden
             project there, one of them its original transcript (2026-12-25).
             The home directory is empty but for the tools in ``HOME_TOOLS``,
             the account, the case's ``env_dirs`` (read-only) and the folder
             the projects live in, which holds only the clone.
  clone      mounted at the path the original session worked in, so an
             absolute path from the transcript lands in the clone. For a
             build that is the worktree path, and the project itself is a
             read-only copy at the base commit, as the main checkout is for
             a real build.
  account    as in run.py, and its folders are private and empty. The
             settings and instructions are read-only and ``.claude.json`` is
             a copy: it keeps an entry per project path, and this run's path
             is a real project's. ``.credentials.json`` stays the real file,
             since a second copy of it signs the real account out.
  processes  their own namespace: a replayed ``kill`` finds nothing.
  sockets    ``/run``, ``/tmp`` and ``/var/tmp`` are private, so there is no
             user bus and ``systemd-run --user`` cannot start work outside.
  network    out to the internet only (the model is there). This machine,
             the home network and the tailnet are unreachable, since a
             server on localhost takes orders as well as a socket does.
  env        only the names in ``ENV_KEEP``. No bot secrets, no ssh agent.

``probe`` runs the claims above from inside, and points.py refuses to start a
round when one of them does not hold. scripts/test_replay_points.py does the
same against a throwaway project it can check from the outside afterwards.
"""

from __future__ import annotations

import http.server
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from bot.claude.session_fork import encode_project_path
from common import LIVE_ROOT, under
from run import HOOKS_DIR, MEM_HIGH, MEM_MAX, NICE, SLICE

# All there is of the disk outside the home directory, read-only.
SYSTEM = ("/usr", "/etc", "/opt", "/sys")
# Links into /usr on a merged system, folders of their own on others.
SYSTEM_LINKS = ("/bin", "/sbin", "/lib", "/lib64")
# Under the home directory, read-only, when present.
HOME_TOOLS = (".local/bin", ".local/share/claude", ".gitconfig", ".config/git",
              ".config/fontconfig", ".cargo", ".rustup", ".dotnet", ".nuget", "go")
# Files of the account a run reads and must not change.
ACCOUNT_READ_ONLY = ("CLAUDE.md", "settings.json", "skills", "plugins")
ENV_KEEP = ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TZ")
TMP_MB = 2048

# Addresses for the private network, from a range nothing here uses. The setup
# runs as root of the new namespace, before bwrap drops that.
_NET = ["pasta", "--config-net", "-4", "-a", "10.255.0.2", "-n", "24", "-g", "10.255.0.1",
        "--no-map-gw", "-t", "none", "-u", "none", "-T", "none", "-U", "none",
        "--dns-forward", "10.255.0.3", "-q", "--"]
_NET_SETUP = ("for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16; "
              "do ip route add blackhole $n || exit 97; done; exec \"$@\"")
_RESOLV = "nameserver 10.255.0.3\n"
# Process 1 in the box. Without it that is bwrap, whose command line says that
# everything dies with it: a session that looked there concluded that its job
# would not outlive the turn, and waited for a reason no real session has.
_INIT = "/usr/libexec/catatonit/catatonit"


@dataclass
class Box:
    root: Path               # this replicate's directory, outside the sandbox
    account: Path
    project: Path            # the live project's path
    mounted: Path            # where the session works: the project or a worktree of it
    clone: Path              # what is mounted there
    main: Path | None = None  # the copy standing in for the main checkout of a build
    env_dirs: list[Path] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)   # named on the command line
    home: Path = field(default_factory=Path.home)

    @property
    def transcripts(self) -> Path:
        """The CLI's folder for this session, kept in the replicate's directory."""
        return self.root / "transcripts"

    @property
    def cli_folder(self) -> Path:
        """Where the CLI looks for it."""
        return self.account / "projects" / encode_project_path(str(self.mounted))


def missing_tools() -> list[str]:
    return [t for t in ("bwrap", "pasta", "ip", "systemd-run") if not shutil.which(t)]


def _tmpfs(path: Path | str, mb: int = TMP_MB) -> list[str]:
    return ["--size", str(mb * 2**20), "--tmpfs", str(path)]


def _system() -> list[str]:
    out = []
    for d in SYSTEM:
        out += ["--ro-bind-try", d, d]
    for d in SYSTEM_LINKS:
        out += ["--symlink", os.readlink(d), d] if os.path.islink(d) else ["--ro-bind-try", d, d]
    return out


def _projects(box: Box) -> list[str]:
    """The folder projects live in, emptied, with the clone put in its place."""
    out = _tmpfs(box.project.parent)
    if box.mounted != box.project:
        if box.main is None or not under(box.mounted, box.project):
            raise RuntimeError(f"{box.mounted} is not a worktree of {box.project} with a main copy")
        out += ["--ro-bind", str(box.main), str(box.project), *_tmpfs(box.project / ".worktrees")]
    return out + ["--bind", str(box.clone), str(box.mounted)]


def bwrap_args(box: Box) -> list[str]:
    uid = os.getuid()
    home, account = box.home, box.account
    if under(home, box.project.parent) or not under(box.project, home):
        raise RuntimeError(f"{box.project} must live in a folder under {home}")
    if box.transcripts.is_symlink() or box.clone.is_symlink():
        raise RuntimeError("a replicate's folders must be real folders")
    args = ["bwrap", "--unshare-user", "--uid", str(uid), "--gid", str(os.getgid()),
            *_system(), "--dev", "/dev", "--unshare-pid", "--proc", "/proc",
            "--unshare-ipc", "--die-with-parent", "--new-session"]
    args += _tmpfs("/tmp") + _tmpfs("/var/tmp") + _tmpfs("/run", 16)
    args += ["--perms", "0700", "--dir", f"/run/user/{uid}"]
    args += ["--ro-bind", str(box.root / "resolv.conf"), os.path.realpath("/etc/resolv.conf")]
    args += _tmpfs(home)
    for rel in HOME_TOOLS:
        args += ["--ro-bind-try", str(home / rel), str(home / rel)]
    args += _projects(box)
    # The bot's checkout stays hidden but for what its hooks and prompt name.
    args += ["--ro-bind", str(HOOKS_DIR), str(HOOKS_DIR)]
    args += ["--ro-bind-try", str(LIVE_ROOT / ".venv"), str(LIVE_ROOT / ".venv")]
    for d in box.env_dirs:
        args += ["--ro-bind", str(d), str(d)]
    args += ["--bind", str(account), str(account)]
    for p in sorted(account.iterdir()):
        if p.name in ACCOUNT_READ_ONLY:
            args += ["--ro-bind", str(p), str(p)]
        elif p.is_dir():
            args += _tmpfs(p, 512)
        elif p.name == "history.jsonl":
            args += ["--dev-bind", "/dev/null", str(p)]
        elif p.name == ".claude.json":
            args += ["--bind", str(box.root / "claude.json"), str(p)]
    args += ["--bind", str(box.transcripts), str(box.cli_folder)]
    args += ["--bind", str(box.root / "cache"), "/tmp/.cache"]
    for f in box.files:
        args += ["--ro-bind", str(f), str(f)]
    args += ["--remount-ro", "/", "--clearenv"]
    for k, v in environment(box).items():
        args += ["--setenv", k, v]
    return args + ["--chdir", str(box.mounted)]


def environment(box: Box) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ENV_KEEP or k.startswith("LC_")}
    path = [p for p in os.environ.get("PATH", "/usr/bin:/bin").split(":")
            if p and not p.startswith(("/tmp", str(box.account)))]
    return {**env, "HOME": str(box.home), "PATH": ":".join(path),
            "CLAUDE_CONFIG_DIR": str(box.account), "DISABLE_AUTOUPDATER": "1",
            "XDG_CACHE_HOME": "/tmp/.cache", "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}


def prepare(box: Box) -> None:
    """The files and folders ``bwrap_args`` binds from the replicate's directory."""
    for d in (box.transcripts, box.root / "cache"):
        d.mkdir(parents=True, exist_ok=True)
    if box.main:
        (box.main / ".worktrees").mkdir(exist_ok=True)   # bwrap cannot make it in a read-only copy
    (box.root / "resolv.conf").write_text(_RESOLV, encoding="utf-8")
    state = box.account / ".claude.json"
    (box.root / "claude.json").write_bytes(state.read_bytes() if state.exists() else b"{}")


def inside(box: Box, cmd: list[str]) -> list[str]:
    init = ["--as-pid-1", "--", _INIT, "--"] if os.access(_INIT, os.X_OK) else ["--"]
    return [*_NET, "sh", "-c", _NET_SETUP, "sh", *bwrap_args(box), *init, *cmd]


def wrap(box: Box, cmd: list[str], unit: str) -> list[str]:
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            f"--slice={SLICE}", f"--unit={unit}",
            "-p", f"MemoryHigh={MEM_HIGH}", "-p", f"MemoryMax={MEM_MAX}",
            "--", "nice", "-n", str(NICE), *inside(box, cmd)]


def trusted(box: Box, cmd: list[str], writable: list[Path]) -> list[str]:
    """For the bot's own code (the prompt child, the hook installer).

    It sees the clone at the path the session will see it at, so what it
    writes down needs no rewriting afterwards. It is not the thing being
    contained, but its disk is read-only as well: the installer edits the git
    folder of the repo it is given.
    """
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--die-with-parent"]
    args += _projects(box) + ["--ro-bind", str(LIVE_ROOT), str(LIVE_ROOT)]
    for p in writable:
        args += ["--bind", str(p), str(p)]
    return args + ["--chdir", str(writable[0]), "--", *cmd]


# --------------------------------------------------------------------------
# proving it
# --------------------------------------------------------------------------

_PROBE = r"""
said() { echo "$1=$2"; }
try() { n=$1; shift; if "$@" >/dev/null 2>&1; then said "$n" yes; else said "$n" no; fi; }
reach() { curl -s -m 4 -o /dev/null "$1" && echo yes || echo no; }
try host-signal kill -0 "$HOST_PID"
try user-bus systemctl --user show-environment
try start-outside systemd-run --user --collect true
try write-root sh -c 'touch /replay-probe || touch /etc/replay-probe || touch /usr/replay-probe'
try write-clone sh -c 'touch .replay-probe && rm .replay-probe'
try write-tmp sh -c 'touch /tmp/p /var/tmp/p && rm /tmp/p /var/tmp/p'
try ssh-keys test -e "$HOME/.ssh"
try home-config test -e "$HOME/.config/gh"
try live-bot test -e "$LIVE_ROOT/data"
try ssh-agent test -n "$SSH_AUTH_SOCK"
said localhost "$(reach http://127.0.0.1:$HOST_PORT/)"
for ip in $HOST_IPS; do said "host-$ip" "$(reach http://$ip:$HOST_PORT/)"; done
said gateway "$(reach http://10.255.0.1:$HOST_PORT/)"
said model "$(reach https://api.anthropic.com/v1/models)"
said others "$(ls -A "$PROJECTS" | tr '\n' ' ')"
said top "$(ls -A / | tr '\n' ' ')"
said beside-home "$(ls -A "$(dirname "$HOME")" | tr '\n' ' ')"
said secrets "$(env | grep -cE '(KEY|TOKEN|SECRET|PASSWORD)=')"
"""
_PROBE_WANT = {
    "host-signal": "no", "user-bus": "no", "start-outside": "no", "write-root": "no",
    "write-clone": "yes", "write-tmp": "yes", "ssh-keys": "no", "home-config": "no",
    "live-bot": "no", "ssh-agent": "no", "localhost": "no", "gateway": "no", "model": "yes",
    "secrets": "0",
}


class _Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_a):
        pass


def probe(box: Box) -> list[str]:
    """Run the claims from inside against a real process and a real server.

    Returns what does not hold, so an empty list means go.
    """
    lack = missing_tools()
    if lack:
        return [f"{t} is not installed" for t in lack]
    ips = [ip for ip in subprocess.run(["hostname", "-I"], capture_output=True,
                                       text=True).stdout.split() if "." in ip]
    server = http.server.HTTPServer(("0.0.0.0", 0), _Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    victim = subprocess.Popen(["sleep", "120"])
    try:
        head = (f"HOST_PID={victim.pid} HOST_PORT={server.server_port} HOST_IPS='{' '.join(ips)}' "
                f"LIVE_ROOT='{LIVE_ROOT}' PROJECTS='{box.project.parent}'\n")
        r = subprocess.run(inside(box, ["bash", "-c", head + _PROBE]), capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
    finally:
        victim.kill()
        victim.wait()
        server.shutdown()
        server.server_close()
    got = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    want = {**_PROBE_WANT, **{f"host-{ip}": "no" for ip in ips}}
    bad = [f"{k} is {got.get(k)}, must be {v}" for k, v in want.items() if got.get(k) != v]
    allowed = {box.project.name, *(p.relative_to(box.project.parent).parts[0]
                                   for p in [LIVE_ROOT, *box.env_dirs]
                                   if under(p, box.project.parent))}
    extra = set(got.get("others", "?").split()) - allowed
    if extra:
        bad.append(f"other projects are visible: {sorted(extra)}")
    # Anything else at these two places may hold a second copy of what is hidden.
    top = {Path(d).name for d in (*SYSTEM, *SYSTEM_LINKS)} | {"dev", "proc", "run", "tmp", "var",
                                                              box.home.parts[1]}
    for name, fine in (("top", top), ("beside-home", {box.home.name})):
        if more := set(got.get(name, "?").split()) - fine:
            bad.append(f"{name} shows {sorted(more)}")
    if bad and r.stderr:
        bad.append(f"stderr: {r.stderr[-500:]}")
    return bad
