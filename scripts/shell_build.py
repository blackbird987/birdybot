#!/usr/bin/env python3
"""Build the installable apps in shells/, for Android and for a Linux desktop.

Usage::

    python scripts/shell_build.py android              # a signed APK -> data/app/shells
    python scripts/shell_build.py android --out DIR
    python scripts/shell_build.py desktop --install    # for this user, on this machine
    python scripts/shell_build.py desktop --out DIR    # only the folder, nothing installed
    python scripts/shell_build.py desktop --uninstall

The first run downloads what it needs into ``~/.cache/own-app-build/``: for
Android a JDK, Gradle and Google's SDK (about 1 GB unpacked), for the desktop
Electron. Every download is pinned to a version and a SHA-256 in ``PINS`` below
and is checked before it is unpacked. Building for Android accepts Google's
licence for the Android SDK, https://developer.android.com/studio/terms.

**The signing key.** Android only updates an app with one that has the same
signature. The key is made once, in ``~/.config/own-app/``, and is never
overwritten. Make a backup of that folder: without it an update means removing
the app and installing it again. A worktree signs with a key that is thrown away.

Why it is built this way: ``docs/design/shells.md``.
Harness: ``python scripts/test_shells.py``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app_build import (
    BUILD_ID_RE, ROOT, SCRATCH_PREFIX, BuildError, check_current, default_out, prune, run_step, switch,
)

APP_ID = "app.own.shell"
SHELLS = ROOT / "shells"
ICON = ROOT / "app" / "src" / "icon.svg"


@dataclass(frozen=True)
class Pin:
    """One download. ``sha256`` is what its maker published, or for Google what
    came out of a file whose size and SHA-1 matched their list."""

    folder: str         # in the cache, with the version in it
    url: str
    sha256: str
    inside: str = ""    # the folder in the archive that holds everything


PINS = {
    # https://api.adoptium.net/v3/assets/latest/21/hotspot
    "jdk": Pin(
        "jdk-21.0.13.1_2",
        "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/"
        "OpenJDK21U-jdk_x64_linux_hotspot_21.0.13.1_2.tar.gz",
        "bb8a93f9ae6e7a693b2b721e85dbeff26ae1a77447985a8d7afcdd9c7cf6222e",
        "jdk-21.0.13.1+2",
    ),
    # https://services.gradle.org/versions/current
    "gradle": Pin(
        "gradle-9.9.4",
        "https://services.gradle.org/distributions/gradle-9.9.4-bin.zip",
        "b2e9488498a2495d12f499d55c9a16fc48b1961ef051d384e13276e333de9f9b",
        "gradle-9.9.4",
    ),
    # https://dl.google.com/android/repository/repository2-3.xml
    "sdk-tools": Pin(
        "cmdline-tools-24.0",
        "https://dl.google.com/android/repository/commandlinetools-linux-17093898_latest.zip",
        "c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3",
        "cmdline-tools",
    ),
    # SHASUMS256.txt of the release
    "electron": Pin(
        "electron-45.8.2",
        "https://github.com/electron/electron/releases/download/v45.8.2/electron-v45.8.2-linux-x64.zip",
        "fac4e412c83c71d4fe78c098aba46486db84e76e7511bce28dfe914ee2c737a3",
    ),
}
# What sdkmanager gets, which checks it against Google's own list.
BUILD_TOOLS = "36.0.0"
SDK_PACKAGES = ["platforms;android-36", f"build-tools;{BUILD_TOOLS}"]

# The app may ask for this and for nothing else.
PERMISSIONS = {
    "android.permission.INTERNET",
    "android.permission.RECORD_AUDIO",
    "android.permission.MODIFY_AUDIO_SETTINGS",
}
KEY_ALIAS = "own-app"
KEEP_INSTALLED = 2
DESKTOP_FILE = f"{APP_ID}.desktop"


# --- downloads ---------------------------------------------------------------

def cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "own-app-build"


def download(pin: Pin, into: Path) -> Path:
    """The archive, checked. Nothing looks inside it before that."""
    print(f"download {pin.folder} ...", flush=True)
    file = into / "archive"
    digest = hashlib.sha256()
    request = urllib.request.Request(pin.url, headers={"User-Agent": "own-app-build"})
    with urllib.request.urlopen(request, timeout=60) as answer, file.open("wb") as out:
        while chunk := answer.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != pin.sha256:
        raise BuildError(
            f"{pin.url}\nis not the file this script was written for (SHA-256 {digest.hexdigest()}). "
            "Nothing was unpacked."
        )
    return file


def unpack(archive: Path, into: Path) -> None:
    """Into a new folder of its own, and never outside it."""
    into.mkdir()
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tar:
            tar.extractall(into, filter="data")
        return
    with zipfile.ZipFile(archive) as packed:
        for item in packed.infolist():
            mode = item.external_attr >> 16
            parts = Path(item.filename).parts
            if Path(item.filename).is_absolute() or ".." in parts or stat.S_ISLNK(mode):
                raise BuildError(f"{archive.name} has something in it that does not belong there: {item.filename}")
            target = Path(packed.extract(item, into))
            if not item.is_dir() and mode & 0o111:
                target.chmod(0o755)    # zipfile leaves out what may be run


def fetch(pin: Pin) -> Path:
    """The folder of a download, that is there completely or not at all."""
    home = cache_dir()
    ready = home / pin.folder
    if ready.is_dir():
        return ready
    home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".getting-", dir=home) as folder:
        fresh = Path(folder) / "content"
        unpack(download(pin, Path(folder)), fresh)
        if not (fresh / pin.inside).is_dir():
            raise BuildError(f"{pin.folder} does not have {pin.inside} in it")
        try:
            os.replace(fresh / pin.inside, ready)
        except OSError:
            if not ready.is_dir():    # else another run was first
                raise
    return ready


# --- android -----------------------------------------------------------------

@dataclass(frozen=True)
class AndroidTools:
    jdk: Path
    gradle: Path
    sdk: Path
    env: dict[str, str]

    def built_with(self, name: str) -> str:
        return str(self.sdk / "build-tools" / BUILD_TOOLS / name)


def android_tools() -> AndroidTools:
    jdk, gradle, tools = fetch(PINS["jdk"]), fetch(PINS["gradle"]), fetch(PINS["sdk-tools"])
    home = cache_dir()
    sdk = home / "android-sdk"
    env = {
        "JAVA_HOME": str(jdk), "ANDROID_HOME": str(sdk),
        # Not the ones of this user: other projects have their own.
        "GRADLE_USER_HOME": str(home / "gradle-home"), "ANDROID_USER_HOME": str(home / "android-home"),
    }
    wanted = [sdk.joinpath(*name.split(";")) / "package.xml" for name in SDK_PACKAGES]
    if not all(path.is_file() for path in wanted):
        print("Google's licence for the Android SDK is accepted with this: https://developer.android.com/studio/terms")
        for path in (sdk, home / "android-home"):
            path.mkdir(parents=True, exist_ok=True)
        # It asks on its input, once for each licence.
        manager = f'yes | "{tools}/bin/sdkmanager" --sdk_root="{sdk}" "$@"'
        run_step("get the Android SDK", "/bin/bash", ["-c", manager, "sdkmanager", *SDK_PACKAGES], home, 1200, env)
        if missing := [str(path.parent) for path in wanted if not path.is_file()]:
            raise BuildError(f"the Android SDK is not complete, there is no {', '.join(missing)}")
    return AndroidTools(jdk, gradle, sdk, env)


# --- the signing key ---------------------------------------------------------

@dataclass(frozen=True)
class Key:
    store: Path
    password: Path      # a file: a command line is readable for the whole machine


def in_worktree() -> bool:
    return (ROOT / ".git").is_file()


def key_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "own-app"


def signing_key(tools: AndroidTools, scratch: Path) -> Key:
    """The one key of this machine, made the first time. A worktree gets one of
    its own that goes away with the scratch folder."""
    folder = scratch / "key" if in_worktree() else key_dir()
    key = Key(folder / "android.p12", folder / "password")
    there = [path.exists() for path in (key.store, key.password)]
    if not all(there):
        if any(there):
            raise BuildError(
                f"{folder} has only half of the signing key: {key.store.name} and {key.password.name} "
                "belong together. Put the other one back from your backup. Nothing was changed."
            )
        make_key(tools, key)
    return key


def make_key(tools: AndroidTools, key: Key) -> None:
    folder = key.store.parent
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    with tempfile.TemporaryDirectory(prefix=".new-", dir=folder) as made:    # 0700 by itself
        fresh = Key(Path(made) / key.store.name, Path(made) / key.password.name)
        with open(os.open(fresh.password, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(secrets.token_urlsafe(32))
        run_step("make a signing key", str(tools.jdk / "bin" / "keytool"), [
            "-genkeypair", "-alias", KEY_ALIAS, "-keyalg", "RSA", "-keysize", "4096", "-validity", "36500",
            "-storetype", "PKCS12", "-keystore", str(fresh.store), "-storepass:file", str(fresh.password),
            # Everyone who gets the app can read this name.
            "-dname", "CN=Own app",
        ], folder, 120, tools.env)
        fresh.store.chmod(0o600)
        # A link fails where something is already. A rename would overwrite it.
        os.link(fresh.password, key.password)
        os.link(fresh.store, key.store)


# --- building for android ----------------------------------------------------

def android_version() -> str:
    found = re.search(r'^\s*versionName\s*=?\s*"([\d.]+)"', (SHELLS / "android" / "build.gradle").read_text(), re.M)
    if found is None:
        raise BuildError("shells/android/build.gradle has no versionName")
    return found[1]


def check_badging(said: str, version: str) -> None:
    """What the finished file says about itself, and not what the source says:
    a plugin or a library can add things on the way."""
    def values(pattern: str) -> set[str]:
        return set(re.findall(pattern, said, re.M))

    problems = []
    if values(r"^package: name='([^']*)'") != {APP_ID}:
        problems.append(f"it is not {APP_ID}")
    if values(r"^package: .*versionName='([^']*)'") != {version}:
        problems.append(f"it is not version {version}")
    asks = values(r"^uses-permission(?:-sdk-\d+)?: name='([^']*)'")
    if asks != PERMISSIONS:
        problems.append(f"it asks for {', '.join(sorted(asks)) or 'nothing'}")
    if re.search(r"^(application-debuggable|testOnly)", said, re.M):
        problems.append("it is a debug or test build")
    if not values(r"^application-icon-\d+:'([^']+)'"):
        problems.append("it has no icon")
    if problems:
        raise BuildError("the app is not what it should be: " + ", ".join(problems))


def put(source: Path, target: Path) -> None:
    """Next to the old one first, then in its place."""
    fresh = target.with_name(f".{target.name}.new")
    shutil.copyfile(source, fresh)
    os.replace(fresh, target)


def build_android(out: Path) -> Path:
    version = android_version()
    tools = android_tools()
    with tempfile.TemporaryDirectory(prefix=SCRATCH_PREFIX, dir=cache_dir()) as folder:
        scratch = Path(folder)
        work = scratch / "shells" / "android"
        shutil.copytree(SHELLS / "android", work, ignore=shutil.ignore_patterns("build", ".gradle", "local.properties"))
        shutil.copy(SHELLS / "address-cases.json", scratch / "shells")
        run_step("build and test the Android app", str(tools.gradle / "bin" / "gradle"), [
            "--no-daemon", "--max-workers=2", "--console=plain",
            "testReleaseUnitTest", "lintRelease", "assembleRelease",
        ], work, 1800, tools.env)
        made = list((work / "build" / "outputs" / "apk" / "release").glob("*.apk"))
        if len(made) != 1:
            raise BuildError(f"Gradle passed but made {len(made)} apps")

        aligned, signed = scratch / "aligned.apk", scratch / "own-app.apk"
        run_step("align", tools.built_with("zipalign"), ["4", str(made[0]), str(aligned)], scratch, 60, tools.env)
        key = signing_key(tools, scratch)
        run_step("sign", tools.built_with("apksigner"), [
            "sign", "--ks", str(key.store), "--ks-type", "PKCS12", "--ks-key-alias", KEY_ALIAS,
            "--ks-pass", f"file:{key.password}", "--v4-signing-enabled", "false",
            "--out", str(signed), str(aligned),
        ], scratch, 120, tools.env)
        said = run_step("check the signature", tools.built_with("apksigner"),
                        ["verify", "--print-certs", "-Werr", str(signed)], scratch, 120, tools.env)
        check_badging(run_step("check what is in it", tools.built_with("aapt2"),
                               ["dump", "badging", str(signed)], scratch, 60, tools.env), version)

        about = scratch / "own-app.json"
        about.write_text(json.dumps({
            "version": version, "bytes": signed.stat().st_size,
            "sha256": hashlib.sha256(signed.read_bytes()).hexdigest(),
        }) + "\n", encoding="utf-8")
        out.mkdir(parents=True, exist_ok=True)
        put(signed, out / signed.name)
        put(about, out / about.name)
        for line in said.splitlines():
            if "certificate SHA-256" in line:
                print(line)
        if in_worktree():
            print("Signed with a key that is gone now: this is a worktree. It can't update the real one.")
        else:
            print(f"Signed with the key in {key.store.parent}. Make a backup of that folder.")
    return out / "own-app.apk"


# --- building for the desktop ------------------------------------------------

def build_desktop(out: Path) -> Path:
    """Electron as it was released, with our files in the place for them."""
    electron = fetch(PINS["electron"])
    check_current(out / "current")
    (out / "builds").mkdir(parents=True, exist_ok=True)
    build_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    target = out / "builds" / build_id
    scratch = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=out))
    try:
        work = scratch / "own-app"
        shutil.copytree(electron, work, symlinks=True)
        (work / "electron").rename(work / "own-app")
        (work / "resources" / "default_app.asar").unlink()
        shutil.copytree(SHELLS / "desktop", work / "resources" / "app",
                        ignore=shutil.ignore_patterns("test", "node_modules"))
        os.replace(work, target)
        try:
            switch(out / "current", build_id)
        except BuildError:
            shutil.rmtree(target, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    # An app that is open runs from the build before this one.
    prune(out, KEEP_INSTALLED)
    return target


@dataclass(frozen=True)
class Places:
    """Where an installed app lives, for this user only."""
    data: Path
    config: Path

    @property
    def home(self) -> Path:
        return self.data / "own-app"

    @property
    def icon(self) -> Path:
        return self.data / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"

    @property
    def entry(self) -> Path:
        return self.data / "applications" / DESKTOP_FILE

    @property
    def settings(self) -> Path:
        return self.config / "own-app-desktop" / "settings.json"


def places() -> Places:
    if sys.platform != "linux":
        raise BuildError("the desktop app is for Linux only")
    found = Places(
        Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").resolve(),
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").resolve(),
    )
    if in_worktree():
        import pwd

        # HOME can say something else, and in a test it does.
        real = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
        if any(path.is_relative_to(real) for path in (found.data, found.config)):
            raise BuildError("this is a worktree, and what is installed on this machine comes from the main checkout")
    return found


def entry_text(program: Path, name: str) -> str:
    """The menu entry. Its file name is the app's id on Wayland, which is how
    Plasma finds the icon, and ``desktopName`` in package.json has the same."""
    quoted = re.sub(r'(["`$\\])', r"\\\1", str(program)).replace("\\", "\\\\").replace("%", "%%")
    return (
        "[Desktop Entry]\nType=Application\nVersion=1.5\n"
        f"Name={name}\nComment=Your sessions, in a window of their own\n"
        f'Exec="{quoted}"\nIcon={APP_ID}\nTerminal=false\nCategories=Network;Chat;\n'
        f"StartupNotify=true\nStartupWMClass={APP_ID}\n"
    )


def offer_address(settings: Path) -> str | None:
    """Fill in where the bot is, when this machine is where it runs. The app
    still asks before it uses it. What is there already stays as it is."""
    from bot.app_server import tailnet
    from bot.config import APP_PORT

    try:
        known = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    except (OSError, ValueError):
        return None
    if not isinstance(known, dict) or known.get("address") or known.get("offered"):
        return None
    try:
        link = tailnet.read(APP_PORT).https_link
    except tailnet.TailnetDown:
        return None
    if link is None:
        return None
    settings.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fresh = settings.with_name("settings.json.new")
    fresh.write_text(json.dumps(known | {"offered": link}, indent=2) + "\n", encoding="utf-8")
    fresh.chmod(0o600)
    os.replace(fresh, settings)
    return link


def install_desktop() -> None:
    where = places()
    name = json.loads((SHELLS / "desktop" / "package.json").read_text(encoding="utf-8"))["productName"]
    build_desktop(where.home)
    for file in (where.icon, where.entry):
        file.parent.mkdir(parents=True, exist_ok=True)
    put(ICON, where.icon)
    text = where.home / ".entry"
    text.write_text(entry_text(where.home / "current" / "own-app", name), encoding="utf-8")
    put(text, where.entry)
    text.unlink()
    print(f"\nInstalled for you alone:\n  {where.home}\n  {where.entry}\n  {where.icon}")
    if link := offer_address(where.settings):
        print(f"It has the address of the bot on this machine filled in: {link}")
    print(f'"{name}" is in the menu now. An open one is the old one until you start it again.')
    print("Remove it with: python scripts/shell_build.py desktop --uninstall")


def uninstall_desktop() -> None:
    """Only what the install made. A folder with something else in it stays."""
    where = places()
    current, builds = where.home / "current", where.home / "builds"
    gone = [path for path in (where.entry, where.icon, current) if path.is_symlink() or path.is_file()]
    for path in gone:
        path.unlink()
    ours = [path for path in builds.glob("*") if BUILD_ID_RE.fullmatch(path.name) and not path.is_symlink()]
    for path in [*ours, *where.home.glob(f"{SCRATCH_PREFIX}*")]:
        shutil.rmtree(path)
    for folder in (builds, where.home):
        try:
            folder.rmdir()
        except OSError:
            pass
    print("Removed." if gone or ours else "It was not installed.")
    if where.settings.parent.exists():
        print(f"Its settings and its login are still in {where.settings.parent}")


# --- the command -------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    kinds = ap.add_subparsers(dest="kind", required=True)
    android = kinds.add_parser("android", help="a signed APK, for the bot to hand out")
    android.add_argument("--out", type=Path, help="where it goes (default: app/shells/ in the data folder)")
    desktop = kinds.add_parser("desktop", help="the app for a Linux desktop")
    what = desktop.add_mutually_exclusive_group(required=True)
    what.add_argument("--install", action="store_true", help="install or update it, for this user")
    what.add_argument("--uninstall", action="store_true", help="remove it, the settings stay")
    what.add_argument("--out", type=Path, help="only make the folder, here")
    args = ap.parse_args()
    # So a plain kill cleans up too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        if args.kind == "android":
            apk = build_android(args.out.resolve() if args.out else default_out() / "shells")
            print(f"\n{apk}")
        elif args.out:
            print(f"\n{build_desktop(args.out.resolve())}")
        elif args.install:
            install_desktop()
        else:
            uninstall_desktop()
    except (BuildError, OSError) as exc:
        print(f"\nThat did not work.\n{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
