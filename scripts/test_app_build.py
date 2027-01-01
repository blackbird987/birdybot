#!/usr/bin/env python3
"""The web app in app/: nothing private in it, its build script, its own tests.

Three parts, and only the first always runs:

1. What git would push from app/ and shells/: no home folders, e-mail
   addresses, real Discord ids, real addresses in a Tailscale network or em
   dashes, and no installed packages or build output. Everything is text but
   the icons in ICONS, and those hold a picture and nothing else. The web app
   manifest names exactly these icons.
2. ``scripts/app_build.py`` against a tiny fake app without dependencies. Every
   way a build can fail must leave the previous one live. Needs npm, no network.
3. The app's type check, unit tests and a real build. Needs ``app/node_modules``.

This never installs anything. Without npm, parts 2 and 3 are skipped. Without
installed packages part 3 is skipped, unless this branch changes app/: then it
fails and says what to run, because nothing else would test the change.

Run: python scripts/test_app_build.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
sys.path.insert(0, str(ROOT / "scripts"))

import app_build  # noqa: E402

_passed = 0
_failed = 0


def check(name: str, cond: object, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}  {detail}")


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")


# --- 1. what would be pushed ------------------------------------------------

PRIVATE = {
    "home folder": re.compile(r"(?<!\w)/(?:home|Users)/[A-Za-z]|[A-Za-z]:\\+Users\\"),
    # The address rules need a made-up address with a user in front of it.
    "e-mail address": re.compile(r"[\w.+-]+@(?!box\.example\.ts\.net)[\w-]+\.[A-Za-z]{2,}"),
    # Sample ids all start with 90000000, which no Discord id does.
    "Discord id": re.compile(r"(?<!\d)(?!90000000)\d{17,20}(?!\d)"),
    # An invented one is short or ends in "example".
    "Tailscale name": re.compile(r"\b\w[\w-]{3,}(?<!example)\.ts\.net", re.I),
    "em dash": re.compile("\u2014"),
}


# The only files that are not text, for installing the app from a browser. A new
# one goes in here by name: a folder or an ending would let anything through.
ICONS = (
    "app/public/icon-192.png",
    "app/public/icon-512.png",
    "app/public/icon-maskable-192.png",
    "app/public/icon-maskable-512.png",
)
PNG_START = b"\x89PNG\r\n\x1a\n"
# Size, colours, transparency, picture, end. The others hold words, times, a
# place or a camera's name.
PNG_PARTS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}


def png_part(kind: bytes, data: bytes = b"") -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")


def icon_problem(data: bytes) -> str | None:
    """Why this is not a PNG with a picture in it and nothing else."""
    if not data.startswith(PNG_START):
        return "not a PNG"
    at = len(PNG_START)
    while at < len(data):
        size, kind = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8]
        end = at + 12 + size
        if kind not in PNG_PARTS:
            return f"a PNG with {kind!r} in it"
        if data[at:end] != png_part(kind, data[at + 8:end - 4]):
            return "a broken PNG"
        if kind == b"IEND":
            return "a PNG with more after its end" if size or end != len(data) else None
        at = end
    return "a PNG without an end"


def private_things(text: str) -> list[str]:
    return [
        f"line {n}: {what}"
        for n, line in enumerate(text.splitlines(), 1)
        for what, pattern in PRIVATE.items()
        if pattern.search(line)
    ]


def problems_in(name: str, data: bytes) -> list[str]:
    """What is wrong with one file that git would push."""
    # Other people's package names and addresses, written by npm.
    if name == "app/package-lock.json":
        return []
    if name in ICONS:
        problem = icon_problem(data)
        return [f"{name}: {problem}"] if problem else []
    try:
        return [f"{name} {thing}" for thing in private_things(data.decode("utf-8"))]
    except UnicodeDecodeError:
        return [f"{name}: not a text file"]


def test_icon_rule() -> None:
    print("the one kind of file that is not text")
    head = PNG_START + png_part(b"IHDR", bytes(13))
    body, end = png_part(b"IDAT", b"\xff\x00picture"), png_part(b"IEND")
    clean = head + png_part(b"PLTE", bytes(3)) + png_part(b"tRNS", b"\x00") + body + end
    icon = ICONS[0]
    check("a picture and nothing else passes", not problems_in(icon, clean), str(problems_in(icon, clean)))
    for what, data in {
        "words in it": head + png_part(b"tEXt", b"Author\0Somebody") + body + end,
        "a time in it": head + png_part(b"tIME", bytes(7)) + body + end,
        "photo details in it": head + png_part(b"eXIf", b"MM") + body + end,
        "a colour profile in it": head + png_part(b"iCCP", b"screen\0\0") + body + end,
        "bytes after its end": clean + b"more",
        "bytes in its end": head + body + png_part(b"IEND", b"more"),
        "a second picture after it": clean + clean,
        "no end": head + body,
        "a part that is cut off": clean[:-6],
        "a part that is longer than it says": clean.replace(b"picture", b"picture and more"),
        "another kind of file under its name": b"\xff\xd8\xff\xe0 a photo",
        "text under its name": b"hello",
        "nothing in it": b"",
    }.items():
        check(f"one with {what} is refused", problems_in(icon, data))
    for other in ("app/public/other.png", "app/src/icon-192.png", "shells/icon-192.png", f"{icon}.bak"):
        check(f"the same picture is refused as {other}", problems_in(other, clean) == [f"{other}: not a text file"])


def test_nothing_private() -> None:
    print("what git would push from app/ and shells/")
    for bad in ("/home/" + "someone/x", "C:\\" + "Users\\x", "a.b@" + "example.com", "1" * 18):  # portability: ok
        check(f"the scan sees {bad!r}", private_things(bad))
    for bad in ("pc.tail12" + "ab.ts.net", "my-pc" + ".ts.net", "a \u2014 b"):
        check(f"the scan sees {bad!r}", private_things(bad))
    for good in ("#/dense/home/1", "90000000" + "0" * 11, "discord.com/channels/@me", "react@19.3.1"):  # portability: ok
        check(f"the scan lets {good!r} pass", not private_things(good))
    for good in ("https://pc.example.ts.net", "a.ts.net", "https://someone@box.example.ts.net", "https://-box.ts.net"):
        check(f"the scan lets {good!r} pass", not private_things(good))

    tracked = git("ls-files", "-z", "app", "shells").stdout.split("\0")
    # Files that are not committed yet count too, or this would only fail later.
    fresh = git("ls-files", "-z", "--others", "--exclude-standard", "app", "shells").stdout.split("\0")
    files = sorted({f for f in [*tracked, *fresh] if f and (ROOT / f).is_file()})
    check("both have files", {Path(f).parts[0] for f in files} == {"app", "shells"})
    found = [problem for name in files for problem in problems_in(name, (ROOT / name).read_bytes())]
    check("nothing private and no em dash", not found, "; ".join(found[:10]))
    output = [f for f in files if {"node_modules", "dist"} & set(Path(f).parts)]
    check("no installed packages and no build output", not output, str(output[:5]))
    check("every icon in the list is there", set(ICONS) <= set(files), str(set(ICONS) - set(files)))


MANIFEST_LINK = '<link rel="manifest" href="./app.webmanifest" />'


# Where the app may still name Discord, and why there is no way around it.
NAMES_DISCORD = {
    "app/src/screens/pair.tsx": "a first code comes from /app pair when no device is connected",
    "app/src/components/away.tsx": "the one line that says why new sessions and older messages have to wait",
}
_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\"'`])//[^\n]*", re.S)


def leads_to_discord(name: str, text: str) -> str | None:
    """Everything is done in the app itself, so it neither links there nor sends somebody there."""
    if "discord.com" in text or "discord://" in text.lower():
        return "holds an address of Discord"
    if "discord" in _COMMENT.sub("", text).lower() and name not in NAMES_DISCORD:
        return "names Discord to whoever uses the app"
    return None


def test_no_way_out() -> None:
    print("The app sends nobody to Discord")
    check("a link is found", leads_to_discord("a.tsx", 'href="https://discord.com/x"'))
    check("and a sentence", leads_to_discord("a.tsx", "<p>Answer it in Discord</p>"))
    check("a comment is not shown to anybody", leads_to_discord("a.tsx", "/* Like Discord. */ // Discord too\nconst a = 1;") is None)
    shown = [
        p.relative_to(ROOT).as_posix()
        for p in sorted((APP / "src").rglob("*"))
        if p.suffix in (".ts", ".tsx", ".css") and not re.search(r"\.test\.|/test-", p.as_posix())
    ]
    check("there are files to look at", len(shown) > 50, str(len(shown)))
    for name in shown:
        problem = leads_to_discord(name, (ROOT / name).read_text(encoding="utf-8"))
        if problem:
            check(f"{name} stays in the app", False, problem)
    for name in NAMES_DISCORD:
        check(f"{name} still has to", name in shown and "Discord" in _COMMENT.sub("", (ROOT / name).read_text(encoding="utf-8")))


def test_manifest() -> None:
    print("what a browser installs the page with")
    public = APP / "public"
    manifest = json.loads((public / "app.webmanifest").read_text(encoding="utf-8"))
    page = (APP / "index.html").read_text(encoding="utf-8")
    check("the page points to it", MANIFEST_LINK in page)
    # Chrome asks for these, see docs/design/own-app.md.
    check("it is an app with a name and a window of its own",
          manifest["name"] == manifest["short_name"] == "Own app" and manifest["display"] == "standalone"
          and not manifest.get("prefer_related_applications"), str(manifest))
    check("on any path, and without an address in it",
          manifest["id"] == manifest["start_url"] == manifest["scope"] == "./" and "://" not in json.dumps(manifest))
    target = manifest["share_target"]
    params = target["params"]
    check("another app can share a text, a link and pictures with it", target["action"] == "./share" and target["method"] == "POST"
          and target["enctype"] == "multipart/form-data" and all(params[name] == name for name in ("title", "text", "url"))
          and params["files"] == [{"name": "pictures", "accept": ["image/*"]}], str(target))
    worker = (public / "worker.js").read_text(encoding="utf-8")
    check("and the worker takes exactly that", 'here("share")' in worker and 'getAll("pictures")' in worker
          and all(f'text("{name}")' in worker for name in ("title", "text", "url")))
    [colour] = re.findall(r'<meta name="theme-color" content="([^"]+)"', page)
    check("in the colours of the page", manifest["theme_color"] == manifest["background_color"] == colour, colour)
    icons = {f"app/public/{icon['src']}": icon for icon in manifest["icons"]}
    check("it names exactly the icons in the list", sorted(icons) == sorted(ICONS) and len(manifest["icons"]) == len(ICONS), str(sorted(icons)))
    for name, icon in icons.items():
        data = (ROOT / name).read_bytes()
        width, height = (int.from_bytes(data[at:at + 4], "big") for at in (16, 20))
        check(f"{Path(name).name} is the size it says", icon["sizes"] == f"{width}x{height}" and icon["type"] == "image/png", f"{width}x{height}")
    kinds = {(icon["sizes"], icon["purpose"]) for icon in manifest["icons"]}
    check("both sizes, as it is and to cut a shape out of",
          kinds == {(size, purpose) for size in ("192x192", "512x512") for purpose in ("any", "maskable")}, str(kinds))


# --- 2. the build script ------------------------------------------------------

FAKE_SECRET = "APP_BUILD_TEST_KEY"
BUILD_OK = """
import { mkdirSync, writeFileSync } from "node:fs";
mkdirSync("dist");
writeFileSync("dist/index.html", "ok");
writeFileSync("dist/env.json", JSON.stringify(process.env));
"""


def fake_app(at: Path) -> Path:
    at.mkdir()
    package = {"name": "fake", "version": "0.0.0", "private": True}
    (at / "package.json").write_text(json.dumps({
        **package,
        "scripts": {"typecheck": "node typecheck.mjs", "build": "node build.mjs"},
    }), encoding="utf-8")
    (at / "package-lock.json").write_text(json.dumps({
        **package, "lockfileVersion": 3, "requires": True, "packages": {"": package},
    }), encoding="utf-8")
    (at / "typecheck.mjs").write_text("", encoding="utf-8")
    (at / "build.mjs").write_text(BUILD_OK, encoding="utf-8")
    # Must not come along: a stale dist would pass for a fresh one.
    (at / "dist").mkdir()
    (at / "dist" / "index.html").write_text("stale", encoding="utf-8")
    return at


def run_build(app: Path, out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "app_build.py"), "--app-dir", str(app), "--out", str(out)],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
        env={**os.environ, FAKE_SECRET: "must-not-leak"},
    )


def test_build_script(tmp: Path) -> None:
    print("app_build.py against a fake app")
    app, out = fake_app(tmp / "app"), tmp / "out"
    current = out / "current"

    done = run_build(app, out)
    check("a good build passes", done.returncode == 0, done.stderr)
    if done.returncode != 0:
        return
    check("current is a relative link", current.is_symlink() and not os.path.isabs(os.readlink(current)))
    check("it serves the fresh index.html", (current / "index.html").read_text(encoding="utf-8") == "ok")
    check("it prints the path and the build id",
          str(current) in done.stdout and current.resolve().name in done.stdout, done.stdout)
    env = json.loads((current / "env.json").read_text(encoding="utf-8"))
    check("a key in the environment does not reach npm", FAKE_SECRET not in env)
    check("PATH does", any(k.upper() == "PATH" for k in env))

    first = current.resolve()
    good = {name: (app / name).read_text(encoding="utf-8") for name in ("typecheck.mjs", "build.mjs")}
    failures = [
        ("a failing type check", "typecheck.mjs", "console.log('type trouble'); process.exit(2)", "type trouble"),
        ("a failing build", "build.mjs", "console.error('build trouble'); process.exit(1)", "build trouble"),
        ("a build without index.html", "build.mjs", "import 'node:fs'", "index.html"),
    ]
    for name, file, source, words in failures:
        (app / file).write_text(source, encoding="utf-8")
        done = run_build(app, out)
        check(f"{name} fails", done.returncode == 1, str(done.returncode))
        check(f"{name} says why", words in done.stderr, done.stderr)
        check(f"{name} leaves the old build live", current.resolve() == first and (current / "index.html").is_file())
        left = [p.name for p in out.iterdir() if p.name not in ("builds", "current")]
        check(f"{name} leaves nothing behind", not left and len(list((out / "builds").iterdir())) == 1, str(left))
        (app / file).write_text(good[file], encoding="utf-8")

    done = run_build(app, out)
    check("the next good build takes over", done.returncode == 0 and current.resolve() != first, done.stderr)

    second = current.resolve()
    # A leftover that cannot be looked at, like one another build just removed.
    (out / f"{app_build.SCRATCH_PREFIX}gone").symlink_to("nowhere")
    done = run_build(app, out)
    check("trouble with tidying up does not fail a finished build",
          done.returncode == 0 and current.resolve() != second, done.stderr)
    check("but is reported", "could not be cleaned up" in done.stderr, done.stderr)

    real = tmp / "real"
    (real / "current").mkdir(parents=True)
    (real / "current" / "keep.txt").write_text("mine", encoding="utf-8")
    done = run_build(app, real)
    check("a real folder at current is refused", done.returncode == 1 and "real file or folder" in done.stderr, done.stderr)
    check("and left alone", (real / "current" / "keep.txt").is_file() and len(list(real.iterdir())) == 1)


def test_from_head(tmp: Path) -> None:
    print("a build of what is committed")
    repo, out = tmp / "repo", tmp / "from-head"
    repo.mkdir()
    fake_app(repo / "app")
    (repo / ".gitignore").write_text("dist/\n", encoding="utf-8")

    def in_repo(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test", "-c", "commit.gpgsign=false", *args],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout.strip()

    in_repo("init", "-q")
    in_repo("add", "-A")
    in_repo("commit", "-q", "-m", "One")
    first = in_repo("rev-parse", "HEAD:app")
    # Work that is not committed must not go live.
    (repo / "app" / "build.mjs").write_text("process.exit(1)", encoding="utf-8")
    (repo / "app" / "extra.txt").write_text("x", encoding="utf-8")

    (tmp / "one").mkdir()
    app_dir, tree = app_build.committed_app(repo, tmp / "one")
    check("it is the committed app", (app_dir / "build.mjs").read_text(encoding="utf-8") == BUILD_OK
          and not (app_dir / "extra.txt").exists())
    check("and the hash is the one git has for it", tree == first, tree)
    built = app_build.build(app_dir, out, tree)
    note = built.with_name(f"{built.name}.json")
    check("the build is live", (out / "current").resolve() == built)
    check("its source is written down next to it", json.loads(note.read_text(encoding="utf-8")) == {"tree": first})
    check("and not inside it, where it would be served", not list(built.glob("*tree*")) and note.parent == out / "builds")
    try:
        app_build.committed_app(tmp / "one", tmp / "one")
        check("a folder that is no checkout is refused", False)
    except app_build.BuildError:
        check("a folder that is no checkout is refused", True)


def test_prune(tmp: Path) -> None:
    print("pruning")
    out = tmp / "prune"
    names = [f"2026010{n}-120000-abcde{n}" for n in range(1, 7)]
    for name in [*names, "my-own-folder"]:
        (out / "builds" / name).mkdir(parents=True)
        (out / "builds" / f"{name}.json").write_text("{}", encoding="utf-8")
    # Someone went back to the oldest one by hand.
    try:
        (out / "current").symlink_to(Path("builds") / names[0], target_is_directory=True)
    except OSError as exc:
        print(f"  [SKIP] this machine cannot make symlinks: {exc}")
        return
    # Where the Android app is, which scripts/shell_build.py puts there.
    (out / "shells").mkdir()
    (out / "shells" / "own-app.apk").write_bytes(b"x")
    app_build.prune(out, app_build.KEEP_BUILDS)
    check("the Android app next to them stays", (out / "shells" / "own-app.apk").is_file())
    left = {p.name for p in (out / "builds").iterdir()}
    kept = {names[0], *names[-3:], "my-own-folder"}
    check("keeps the newest three, the live one and what is not ours, each with its note",
          left == kept | {f"{name}.json" for name in kept}, str(sorted(left)))


def test_default_out(tmp: Path) -> None:
    print("where it goes without --out")
    from bot import config

    root, data = app_build.ROOT, config.DATA_DIR
    worktree = tmp / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
    try:
        app_build.ROOT = worktree
        config.DATA_DIR = Path("data")
        check("a relative data folder is the checkout's own",
              app_build.default_out() == (worktree / "data" / "app").resolve())
        config.DATA_DIR = tmp / "live"
        try:
            app_build.default_out()
            refused = False
        except app_build.BuildError:
            refused = True
        check("a worktree does not write into the live data folder", refused)
        (worktree / ".git").unlink()
        check("the main checkout does", app_build.default_out() == (tmp / "live" / "app").resolve())
    finally:
        app_build.ROOT, config.DATA_DIR = root, data


# --- 3. the app's own tests ---------------------------------------------------


def app_changed() -> bool:
    if git("status", "--porcelain", "app").stdout.strip():
        return True
    base = git("merge-base", "HEAD", "master").stdout.strip()
    return bool(base) and git("diff", "--quiet", base, "HEAD", "--", "app").returncode == 1


def test_app(npm: str, out: Path) -> None:
    print("the app's type check, unit tests and a real build")
    if not (APP / "node_modules").is_dir():
        how = "cd app && npm ci --ignore-scripts"
        if app_changed():
            check("packages are installed", False, f"this branch changes app/, so run: {how}")
        else:
            print(f"  [SKIP] app/node_modules is missing. To run these: {how}")
        return
    # Side by side. Output to files, so a full pipe cannot stop either one.
    with tempfile.TemporaryDirectory() as logs:
        running = []
        for script, *more in (["typecheck"], ["test"], ["build", "--", "--outDir", str(out), "--emptyOutDir"]):
            log = open(Path(logs) / script, "w+", encoding="utf-8", errors="replace")
            proc = subprocess.Popen([npm, "run", script, *more], cwd=APP, env=app_build.npm_env(),
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=os.name != "nt")
            running.append((script, proc, log))
        try:
            for script, proc, log in running:
                try:
                    code: int | str = proc.wait(timeout=240)
                except subprocess.TimeoutExpired:
                    app_build.stop_tree(proc)
                    code = "timeout"
                log.seek(0)
                said = re.sub(r"\x1b\[[0-9;]*m", "", log.read())
                # The end is mostly one big page dump, so the names come first.
                names = [line.strip() for line in said.splitlines() if re.match(r"\s*(FAIL|\w*Error:) ", line)]
                check(f"npm run {script}", code == 0, "\n".join([f"({code})", *names[:20], said[-3000:]]))
        finally:
            for _, proc, log in running:
                if proc.poll() is None:
                    app_build.stop_tree(proc)
                log.close()
    if not (out / "index.html").is_file():
        return  # the build failed, and that was said above
    check("the built page still points to the manifest by its own name",
          MANIFEST_LINK in (out / "index.html").read_text(encoding="utf-8"))
    for name in ("app.webmanifest", "worker.js", *(Path(icon).name for icon in ICONS)):
        built = out / name
        check(f"{name} came along as it is", built.is_file() and built.read_bytes() == (APP / "public" / name).read_bytes())


def main() -> int:
    test_icon_rule()
    test_nothing_private()
    test_no_way_out()
    test_manifest()
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder).resolve()
        test_default_out(tmp)
        npm = shutil.which("npm")
        if npm is None or shutil.which("node") is None:
            print("  [SKIP] Node.js or npm is not installed: no build and no app tests")
        else:
            test_prune(tmp)
            test_build_script(tmp)
            test_from_head(tmp)
            test_app(npm, tmp / "built")
    print(f"\n{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
