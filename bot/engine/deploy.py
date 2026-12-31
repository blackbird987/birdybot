"""Deploy state tracking — detects version drift after merges."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from bot.fsutil import read_repo_config
from bot.procutil import run_capture
from bot.claude.gitpaths import ref_sha
from bot.store.records import DeployState

log = logging.getLogger(__name__)

DEPLOY_CONFIG_PATH = ".claude/deploy.json"


def _safe_int(value, default: int) -> int:
    """Convert value to int, returning default on failure."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# Version file parsers in priority order
_VERSION_PARSERS: list[tuple[str, str]] = [
    ("pyproject.toml", r'version\s*=\s*"([^"]+)"'),
    ("setup.cfg", r'version\s*=\s*(\S+)'),
    ("package.json", r'"version"\s*:\s*"([^"]+)"'),
    ("Cargo.toml", r'version\s*=\s*"([^"]+)"'),
]

_CSPROJ_ASM_VERSION_RE = re.compile(r"<AssemblyVersion>([^<]+)</AssemblyVersion>", re.IGNORECASE)
_CSPROJ_VERSION_RE = re.compile(r"<Version>([^<]+)</Version>", re.IGNORECASE)


def detect_version(repo_path: str) -> str | None:
    """Detect version from standard version files (pyproject.toml, package.json, etc.)."""
    root = Path(repo_path)

    # Check *.csproj first — authoritative for .NET projects, prevents
    # package.json (often present for tooling) from shadowing the real version.
    for csproj in root.glob("*.csproj"):
        try:
            text = csproj.read_text(encoding="utf-8")
            m = _CSPROJ_ASM_VERSION_RE.search(text)
            if not m:
                m = _CSPROJ_VERSION_RE.search(text)
            if m:
                return m.group(1)
        except Exception:
            pass

    for filename, pattern in _VERSION_PARSERS:
        fpath = root / filename
        if fpath.exists():
            try:
                text = fpath.read_text(encoding="utf-8")
                m = re.search(pattern, text)
                if m:
                    return m.group(1)
            except Exception:
                log.debug("Failed to read %s in %s", filename, repo_path, exc_info=True)

    # Fallback: latest version tag
    return _get_latest_version_tag(repo_path)


def get_head_ref(repo_path: str) -> str:
    """Get short HEAD commit hash."""
    return ref_sha(repo_path, short=True) or ""


def get_latest_version_tag_ref(repo_path: str) -> str:
    """Find the most recent version tag (vX.Y.Z) and return its short commit ref.

    Uses ^{} to dereference annotated tags to their underlying commit,
    so the ref is comparable with HEAD (which is always a commit hash).
    """
    tag = _get_latest_version_tag(repo_path)
    if not tag:
        return ""
    try:
        # ^{} dereferences annotated tags to the commit object
        result = run_capture(
            ["git", "rev-parse", "--short", f"{tag}^{{}}"], cwd=repo_path, timeout=10,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def _get_latest_version_tag(repo_path: str) -> str | None:
    """Get the latest version tag name (vX.Y.Z)."""
    try:
        result = run_capture(
            ["git", "tag", "--list", "v*", "--sort=-version:refname"], cwd=repo_path, timeout=10,
        )
        if result.returncode == 0:
            tags = result.stdout.strip().splitlines()
            for tag in tags:
                tag = tag.strip()
                if re.match(r"^v\d+\.\d+", tag):
                    return tag
    except Exception:
        pass
    return None


def get_unreleased_changes(repo_path: str) -> list[str]:
    """Parse [Unreleased] section from CHANGELOG.md, return bullet items."""
    changelog = Path(repo_path) / "CHANGELOG.md"
    if not changelog.exists():
        return []
    try:
        text = changelog.read_text(encoding="utf-8")
    except Exception:
        return []

    items: list[str] = []
    in_unreleased = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^##\s+\[Unreleased\]", stripped, re.IGNORECASE):
            in_unreleased = True
            continue
        if in_unreleased and stripped.startswith("## "):
            break  # Next version header
        if in_unreleased and stripped.startswith("- "):
            items.append(stripped[2:])
    return items


def get_recent_commits(repo_path: str, since_ref: str, limit: int = 5) -> list[str]:
    """Get recent commit messages since a ref."""
    if not since_ref:
        return []
    try:
        result = run_capture(["git", "log", "--oneline", f"{since_ref}..HEAD", f"-{limit}"],
            cwd=repo_path, timeout=10,
        )
        if result.returncode == 0:
            return [line.strip() for line in result.stdout.strip().splitlines() if line.strip()]
    except Exception:
        pass
    return []


def capture_boot_baselines(store, bot_repo_path: str) -> None:
    """Capture deploy state baselines for all repos at boot time.

    For the bot's own repo: resets baseline (reboot = redeploy).
    For other repos: uses latest version tag as baseline, preserves pending state.
    """
    import os
    bot_norm = os.path.normcase(os.path.normpath(os.path.abspath(bot_repo_path)))

    for repo_name, repo_path in store.list_repos().items():
        head = get_head_ref(repo_path)
        version = detect_version(repo_path)
        is_self = os.path.normcase(os.path.normpath(os.path.abspath(repo_path))) == bot_norm

        if is_self:
            ds = DeployState(
                boot_version=version, boot_ref=head,
                current_version=version, current_ref=head,
                self_managed=True,
                pending_sessions=[], pending_changes=[],
            )
        else:
            tag_ref = get_latest_version_tag_ref(repo_path)
            existing = store.get_deploy_state(repo_name)
            if existing and existing.boot_ref == tag_ref:
                # Tag hasn't changed — preserve accumulated pending state
                existing.current_ref = head
                existing.current_version = version
                # Refresh boot_version in case detection logic improved
                if version:
                    existing.boot_version = version
                ds = existing
            else:
                # New tag appeared (or first boot) — reset pending state
                ds = DeployState(
                    boot_version=version, boot_ref=tag_ref or head,
                    current_version=version, current_ref=head,
                    self_managed=False,
                    pending_sessions=[], pending_changes=[],
                )

        store.set_deploy_state(repo_name, ds)
        log.info(
            "Deploy baseline for %s: version=%s ref=%s self_managed=%s",
            repo_name, ds.boot_version, ds.boot_ref, ds.self_managed,
        )


def update_after_merge(store, inst) -> None:
    """Update deploy state after a successful merge.

    Reads current version and changelog, records the session.
    """
    ds = store.get_deploy_state(inst.repo_name)
    if not ds:
        return

    ds.current_ref = get_head_ref(inst.repo_path)
    ds.current_version = detect_version(inst.repo_path)

    if inst.id not in ds.pending_sessions:
        ds.pending_sessions.append(inst.id)

    # Changelog first, fall back to recent commits
    changes = get_unreleased_changes(inst.repo_path)
    if not changes:
        changes = get_recent_commits(inst.repo_path, ds.boot_ref, limit=5)
    if changes:
        ds.pending_changes = changes

    store.set_deploy_state(inst.repo_name, ds)
    log.info(
        "Deploy state updated for %s: %s -> %s (%d pending sessions)",
        inst.repo_name, ds.boot_version, ds.current_version,
        len(ds.pending_sessions),
    )


# --- Deploy config helpers ---


@dataclass(frozen=True, slots=True)
class LastRun:
    """How the last deploy of a repo went, since the bot started. Redacted."""
    ok: bool
    error: str
    output: str      # the end of it
    at: float


def what_runs(config: dict, repo_path: str) -> tuple[str, str]:
    """The command and the folder it runs in: what somebody is shown before they
    say yes, and what has to be the same when it runs. No command is a restart of
    the bot itself."""
    folder = os.path.realpath(os.path.join(repo_path, str(config["cwd"]))) if config.get("cwd") else repo_path
    return str(config.get("command") or "self"), folder


def make_deploy_config(
    method: str,
    *,
    command: str | None = None,
    label: str = "Reboot",
    cwd: str | None = None,
    timeout: int | None = None,
    source: str = "manual",
    approved: bool = True,
    auto_fix: bool = False,
    auto_fix_redeploy: bool = False,
    auto_fix_retries: int = 1,
) -> dict:
    """Build a deploy config dict with all required fields."""
    cfg: dict = {
        "method": method,
        "label": label,
        "source": source,
        "approved": approved,
    }
    if command is not None:
        cfg["command"] = command
    if cwd is not None:
        cfg["cwd"] = cwd
    if timeout is not None:
        cfg["timeout"] = timeout
    if auto_fix:
        cfg["auto_fix"] = True
    if auto_fix_redeploy:
        cfg["auto_fix_redeploy"] = True
    if auto_fix_retries != 1:
        cfg["auto_fix_retries"] = auto_fix_retries
    return cfg


def is_deploy_protected(existing_config: dict | None, deploy_state: DeployState | None) -> bool:
    """Check if a repo's deploy config should not be overwritten by file scan.

    Protected when: self-managed, manually configured, or deploy state is self-managed.
    """
    if existing_config and existing_config.get("method") == "self":
        return True
    if existing_config and existing_config.get("source") == "manual":
        return True
    if deploy_state and deploy_state.self_managed:
        return True
    return False


def rescan_deploy_config_after_merge(store, repo_name: str, repo_path: str) -> None:
    """Re-scan .claude/deploy.json after a merge and update config if needed.

    Skips repos with protected configs (self-managed or manually set).
    """
    existing = store.get_deploy_config(repo_name)
    ds = store.get_deploy_state(repo_name)
    if is_deploy_protected(existing, ds):
        return
    file_cfg = scan_deploy_config(repo_path)
    if file_cfg:
        store.set_deploy_config(repo_name, _config_from_file(file_cfg))


def _config_from_file(file_cfg: dict) -> dict:
    """An unapproved command config built from a repo's .claude/deploy.json."""
    return make_deploy_config(
        "command",
        command=file_cfg["command"],
        label=file_cfg.get("label", "Deploy"),
        cwd=file_cfg.get("cwd"),
        timeout=file_cfg.get("timeout"),
        source="file", approved=False,
        auto_fix=bool(file_cfg.get("auto_fix")),
        auto_fix_redeploy=bool(file_cfg.get("auto_fix_redeploy")),
        auto_fix_retries=_safe_int(file_cfg.get("auto_fix_retries"), 1),
    )


def auto_register_deploy_configs(store) -> None:
    """At boot, give every repo without a deploy config the one it implies.

    A self-managed repo gets an approved ``self`` config. Any other repo with a
    ``.claude/deploy.json`` gets an unapproved command config, which the user
    approves before its first use. A repo that already has a config is left
    alone; ``rescan_deploy_config_after_merge`` keeps file configs current.
    """
    for name, path in store.list_repos().items():
        ds = store.get_deploy_state(name)
        if store.get_deploy_config(name):
            continue
        if ds and ds.self_managed:
            store.set_deploy_config(name, make_deploy_config(
                "self", source="auto", approved=True,
            ))
            log.info("Auto-registered self-managed deploy config for %s", name)
            continue
        file_cfg = scan_deploy_config(path)
        if file_cfg:
            store.set_deploy_config(name, _config_from_file(file_cfg))
            log.info("Auto-registered file-based deploy config for %s (pending approval)", name)


async def apply_post_merge_deploy(messenger, store, inst) -> None:
    """Run the standard post-merge deploy bookkeeping in lockstep.

    Every merge call site must (1) refresh the repo's deploy state, (2) rescan
    its ``.claude/deploy.json`` in case the merge added/changed it, and (3)
    notify the repo's control room so the Deploy button reflects the new state.
    Keeping the three steps together here prevents the sequence from drifting
    out of sync across the four callers that used to inline it.
    """
    update_after_merge(store, inst)
    rescan_deploy_config_after_merge(store, inst.repo_name, inst.repo_path)
    await messenger.on_deploy_state_changed(inst.repo_name)


def scan_deploy_config(repo_path: str) -> dict | None:
    """Read .claude/deploy.json from a repo if it exists.

    Returns raw file data with at least a 'command' key, or None.
    File-based configs are always command-based; 'method: self' is an
    internal concept handled by auto-detection, not by file convention.
    """
    data = read_repo_config(repo_path, Path(DEPLOY_CONFIG_PATH).name)
    if data is None or "command" not in data:
        return None
    return data
