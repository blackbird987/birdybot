"""/repo: add, create, switch, describe, hide and unhide repos, plus the plain-text fast path."""

from __future__ import annotations

import re
from pathlib import Path

from bot.engine import projects, repo_desc
from bot.platform.base import RequestContext


# --- Natural language repo detection (Tier 1 — fast regex) ---

_FAST_REPO_PATTERNS = [
    # "add repo <name> <path>" / "register repo <name> <path>"
    re.compile(
        r"(?:add|register)\s+(?:a\s+)?(?:repo|repository|project)\s+"
        r"['\"]?(\w[\w-]{2,31})['\"]?\s+(?:at\s+)?['\"]?"
        r"([A-Za-z]:\\[^\s'\"]+|/[^\s'\"]+)['\"]?",
        re.IGNORECASE,
    ),
    # "create repo <name>" / "create a new repo <name>" [+ optional path]
    re.compile(
        r"(?:create|init)\s+(?:a\s+)?(?:new\s+)?(?:repo|repository|project)\s+"
        r"(?:called\s+|named\s+)?['\"]?(\w[\w-]{2,31})['\"]?"
        r"(?:\s+(?:at\s+)?['\"]?([A-Za-z]:\\[^\s'\"]+|/[^\s'\"]+)['\"]?)?$",
        re.IGNORECASE,
    ),
]


def reads_like_repo_command(text: str) -> bool:
    """Whether a typed ``text`` would be taken for a repo command."""
    return any(pat.search(text.strip()) for pat in _FAST_REPO_PATTERNS)


async def _try_fast_repo_command(ctx: RequestContext, text: str) -> bool:
    """Catch very explicit natural-language repo commands. Returns True if handled."""
    stripped = text.strip()
    for i, pat in enumerate(_FAST_REPO_PATTERNS):
        m = pat.search(stripped)
        if not m:
            continue
        if i == 0:  # add/register pattern
            name, path = m.group(1), m.group(2)
            await ctx.messenger.send_text(
                ctx.channel_id, f"Registering repo **{name}** at `{path}`…",
            )
            await on_repo(ctx, f"add {name} {path}")
            return True
        elif i == 1:  # create pattern
            name = m.group(1)
            path = m.group(2) or ""
            await ctx.messenger.send_text(
                ctx.channel_id, f"Creating repo **{name}**…",
            )
            await on_repo(ctx, f"create {name} {path}".strip())
            return True
    return False


# --- /repo ---

def _resolve_default_path(name: str, store) -> tuple[Path, str] | None:
    """Resolve default path for a new repo. Returns (path, source) or None."""
    from bot.config import REPOS_BASE_DIR
    if REPOS_BASE_DIR:
        return REPOS_BASE_DIR / name, "REPOS_BASE_DIR"
    _, active_path = store.get_active_repo()
    if active_path:
        return Path(active_path).parent / name, "sibling of active repo"
    repos = store.list_repos()
    if repos:
        return Path(next(iter(repos.values()))).parent / name, "sibling of first repo"
    return None


async def _create_repo(ctx: RequestContext, text: str) -> bool:
    """Handle /repo create <name> [path] [--github] [--public] [--force]. True when it is there."""
    # --- Parse flags and positional args ---
    tokens = text.split()
    flags = {t for t in tokens if t.startswith("--")}
    positional = [t for t in tokens if not t.startswith("--")]
    github = bool(flags & {"--github", "--gh"})
    public = "--public" in flags
    force = "--force" in flags

    if not positional:
        await ctx.messenger.send_text(
            ctx.channel_id,
            "Usage: /repo create <name> [path] [--github] [--public] [--force]",
        )
        return False
    name = positional[0]
    path_str = " ".join(positional[1:]) if len(positional) > 1 else None

    try:
        projects.check_name(ctx.store, name, similar_ok=force)
    except projects.Refused as no:
        text = no.text
        if no.why == "similar":
            text += (f" Use `/repo switch {no.similar[0]}`, or re-run with --force to "
                     f"create '{name}' anyway.")
        await ctx.messenger.send_text(ctx.channel_id, text)
        return False

    # --- Resolve path ---
    path_source: str | None = None
    if path_str:
        repo_path = Path(path_str.strip("\"'"))
    else:
        resolved = _resolve_default_path(name, ctx.store)
        if resolved is None:
            await ctx.messenger.send_text(
                ctx.channel_id,
                "No repos registered — provide a path: /repo create <name> <path>",
            )
            return False
        repo_path, path_source = resolved

    try:
        made = await projects.create(ctx.store, name, repo_path, similar_ok=force)
    except projects.Refused as no:
        await ctx.messenger.send_text(ctx.channel_id, no.text)
        return False

    # Be explicit when the path is a subdirectory of a larger repo:
    # silent registration of e.g. a dir under an umbrella repo would
    # surprise the user.
    if made.how == "repo":
        msg = f"'{name}' already a git repo — registered and switched: {repo_path}"
    elif made.how == "inside":
        msg = (f"'{name}' is inside the git repo at {made.toplevel} — registered "
               f"this subdirectory and switched: {repo_path}")
    else:
        source_hint = f", default: {path_source}" if path_source else ""
        msg = f"Created '{name}' at {repo_path} (git initialized{source_hint})."
        if github:
            visibility = "public" if public else "private"
            try:
                problem = await projects.put_on_github(name, made.path, visibility)
            except FileNotFoundError:
                msg += "\nGitHub push skipped: `gh` CLI not installed."
            else:
                if problem:
                    msg += f"\nGitHub create failed: {problem}"
                else:
                    msg += f" Made on GitHub ({visibility}), nothing to push yet."

    await ctx.messenger.send_text(ctx.channel_id, msg)
    await projects.settle(ctx.store, ctx.messenger, name, made.path)
    return True


async def _repo_desc(ctx: RequestContext, rest: str) -> None:
    """`/repo desc [name] [<text>|clear]` — the Control Room blurb.

    Setting one writes `<repo>/.claude/repo.json`, not bot state: the sentence
    describes the repo, so it belongs to the repo and travels with a clone.
    """
    repos = ctx.store.list_repos()
    # The thread's own repo wins over the globally active one — /repo desc is
    # typed inside a repo's forum, and defaulting to whatever was switched to
    # last would write the sentence into the wrong repo's .claude/repo.json.
    if ctx.repo_name and ctx.repo_name in repos:
        default, default_path = ctx.repo_name, repos[ctx.repo_name]
    else:
        default, default_path = ctx.store.get_active_repo()
    target, target_path, body = default, default_path, rest

    # `/repo desc <name> <text>` only when the first word really names a
    # registered repo — otherwise the whole of `rest` is the blurb, and a
    # sentence starting with a repo's name would otherwise lose that word.
    first, _, remainder = rest.partition(" ")
    if rest in repos:
        target, target_path, body = rest, repos[rest], ""
    elif first in repos and remainder.strip():
        target, target_path, body = first, repos[first], remainder.strip()

    if not target or not target_path:
        await ctx.messenger.send_text(
            ctx.channel_id, "No repo set. Use /repo add <name> <path>")
        return

    if body:
        text = None if body == "clear" else body.strip('"\'')
        try:
            await projects.describe(ctx.store, target, target_path, text)
        except OSError as e:
            await ctx.messenger.send_text(ctx.channel_id, f"Could not set the description \u2014 {e}")
            return

    blurb = await repo_desc.refresh_repo_description(ctx.store, target, target_path)
    entry = ctx.store.get_repo_description_entry(target) or {}
    source = entry.get("source") or ""

    if body:
        await ctx.messenger.on_repo_meta_changed(target)
    if blurb:
        note = f" (from {source})" if source else ""
        await ctx.messenger.send_text(ctx.channel_id, f"**{target}** — {blurb}{note}")
    else:
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"No description for `{target}`. Set one: `/repo desc <text>`\n"
            f"Otherwise it is read from CLAUDE.md, README.md or package metadata.",
        )


async def _repo_set_visibility(ctx: RequestContext, rest: str, *, hidden: bool) -> None:
    """Handle /repo hide <name...> and /repo unhide <name...>.

    Hiding parks the repo's forum out of the way and drops it from every
    picker; it never unregisters the repo or deletes a thread. Several names
    at once, because a sidebar is decluttered in one go, not one repo per
    command.
    """
    names = [n for n in rest.replace(",", " ").split() if n]
    if not names:
        verb = "hide" if hidden else "unhide"
        await ctx.messenger.send_text(
            ctx.channel_id, f"Usage: /repo {verb} <name> [name ...]")
        return

    done: list[str] = []
    lines: list[str] = []
    for name in names:
        if projects.set_hidden(ctx.store, name, hidden):
            done.append(name)
            await projects.move_forum(ctx.messenger, name, hidden)
        else:
            lines.append(f"❌ `{name}`: not found")

    if done:
        if hidden:
            lines.append(
                f"🙈 Hidden: {', '.join(f'`{n}`' for n in done)}\n"
                f"Nothing was deleted: the repo, its forum and every thread "
                f"in it are intact. Bring it back with "
                f"`/repo unhide {done[0]}`, or it comes back on its own the "
                f"moment work starts in it.")
        else:
            lines.append(f"👁 Visible again: {', '.join(f'`{n}`' for n in done)}")

    await ctx.messenger.send_text(ctx.channel_id, "\n".join(lines))


async def _add_repo(ctx: RequestContext, text: str) -> bool:
    """Handle /repo add <name> <path> [--force]. True when it is there."""
    without = re.sub(r"(^|\s)--force(?=\s|$)", r"\1", text)
    parts = without.strip().split(None, 1)
    if len(parts) < 2:
        await ctx.messenger.send_text(ctx.channel_id, "Usage: /repo add <name> <path>")
        return False
    name, path = parts
    if err := projects.validate_name(name):
        await ctx.messenger.send_text(ctx.channel_id, err)
        return False
    path = str(Path(path.strip("\"'")).resolve())
    if not Path(path).is_dir():
        await ctx.messenger.send_text(ctx.channel_id, f"Directory not found: {path}")
        return False
    try:
        projects.add(ctx.store, name, path, similar_ok=without != text)
    except projects.Refused as no:
        text = no.text
        if no.why == "similar":
            text += (f" Use `/repo switch {no.similar[0]}`, or "
                     f"`/repo add {name} {path} --force` to add it anyway.")
        await ctx.messenger.send_text(ctx.channel_id, text)
        return False
    await ctx.messenger.send_text(ctx.channel_id, f"Repo '{name}' added: {path}")
    await projects.settle(ctx.store, ctx.messenger, name, path)
    return True


async def on_repo(ctx: RequestContext, text: str) -> bool:
    """Any /repo command. True only when it added or made a project."""
    text = text.strip()

    if text.startswith("add "):
        return await _add_repo(ctx, text[4:].strip())

    if text.startswith("create "):
        return await _create_repo(ctx, text[7:].strip())

    if text.startswith("remove "):
        name = text[7:].strip()
        if ctx.store.remove_repo(name):
            await ctx.messenger.send_text(ctx.channel_id, f"Repo '{name}' removed from registry.")
        else:
            await ctx.messenger.send_text(ctx.channel_id, f"Repo '{name}' not found.")

    elif text == "hide" or text.startswith("hide "):
        await _repo_set_visibility(ctx, text[4:].strip(), hidden=True)

    elif text == "unhide" or text.startswith("unhide "):
        await _repo_set_visibility(ctx, text[6:].strip(), hidden=False)

    elif text.startswith("switch "):
        name = text[7:].strip()
        if ctx.store.switch_repo(name):
            _, path = ctx.store.get_active_repo()
            await ctx.messenger.send_text(ctx.channel_id, f"Switched to '{name}': {path}")
        else:
            await ctx.messenger.send_text(ctx.channel_id, f"Repo '{name}' not found.")

    elif text == "desc" or text.startswith("desc "):
        await _repo_desc(ctx, text[4:].strip())

    elif text == "list":
        repos = ctx.store.list_repos()
        active, _ = ctx.store.get_active_repo()
        if repos:
            # Hidden repos are still listed: hiding takes them out of the
            # sidebar and the pickers, not out of the registry, and this is
            # where you go to find one again.
            lines, hidden_lines = [], []
            for name, path in repos.items():
                marker = " *" if name == active else ""
                entry = f"  {name}{marker} → {path}"
                (hidden_lines if ctx.store.is_repo_dormant(name)
                 else lines).append(entry)
            if hidden_lines:
                lines.append("\nHidden (`/repo unhide <name>`):")
                lines.extend(hidden_lines)
            await ctx.messenger.send_text(ctx.channel_id, "\n".join(lines))
        else:
            await ctx.messenger.send_text(ctx.channel_id, "No repos registered.")

    elif text.startswith("deploy"):
        rest = text[6:].strip()
        if rest.startswith("remove "):
            rname = rest[7:].strip()
            ctx.store.remove_deploy_config(rname)
            await ctx.messenger.send_text(ctx.channel_id, f"Deploy config removed for `{rname}`.")
        elif rest == "set" or rest.startswith("set "):
            parts = rest[4:].strip().split(None, 1) if len(rest) > 3 else []
            if len(parts) < 2:
                await ctx.messenger.send_text(ctx.channel_id, "Usage: /repo deploy set <name> <command>")
                return False
            rname, command = parts
            if rname not in ctx.store.list_repos():
                await ctx.messenger.send_text(ctx.channel_id, f"Repo `{rname}` not found.")
                return False
            from bot.engine.deploy import make_deploy_config
            ctx.store.set_deploy_config(rname, make_deploy_config(
                "command", command=command, label="Deploy",
                source="manual", approved=True,
            ))
            await ctx.messenger.send_text(ctx.channel_id, f"Deploy set for `{rname}`: `{command}`")
            await ctx.messenger.on_deploy_state_changed(rname)
        else:
            # Show current deploy configs
            configs = {n: ctx.store.get_deploy_config(n)
                       for n in ctx.store.list_repos() if ctx.store.get_deploy_config(n)}
            if not configs:
                await ctx.messenger.send_text(
                    ctx.channel_id,
                    "No deploy configs.\nUsage: `/repo deploy set <name> <command>`",
                )
            else:
                lines = []
                for n, c in configs.items():
                    status = "approved" if c.get("approved") else "pending approval"
                    cmd = c.get("command", "self")
                    lines.append(f"  **{n}**: `{cmd}` ({status})")
                await ctx.messenger.send_text(ctx.channel_id, "\n".join(lines))

    elif not text:
        name, path = ctx.store.get_active_repo()
        # The Discord switch menu only appears with two or more *visible*
        # repos, so hiding all but one lands here. Say how many are parked,
        # or the repos look lost rather than hidden.
        hidden = ctx.store.list_dormant_repos()
        suffix = (f"\n-# {len(hidden)} hidden - `/repo list` to see them"
                  if hidden else "")
        if name:
            await ctx.messenger.send_text(
                ctx.channel_id, f"Active repo: {name} ({path}){suffix}")
        else:
            await ctx.messenger.send_text(
                ctx.channel_id,
                f"No repo set. Use /repo add <name> <path>{suffix}")

    else:
        await ctx.messenger.send_text(
            ctx.channel_id,
            "Usage: /repo add|remove|create|switch|list|hide|unhide|desc|deploy")
    return False
