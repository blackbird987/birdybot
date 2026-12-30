#!/usr/bin/env python3
"""The installable apps in shells/, as far as that goes without their tools.

Nothing here downloads anything or runs Gradle or Electron. It checks:

1. the rules for addresses and links, with the desktop's own tests. The Java
   twin has the same cases, and those run in every Android build;
2. what both apps must never do: a way in for the page, http to anywhere, a
   backup of the login, a door to the rest of the machine;
3. that what both say about themselves is the same;
4. ``scripts/shell_build.py`` with made-up tools: downloads, the signing key,
   what a worktree may do, and installing and removing on the desktop.

Run: python scripts/test_shells.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import contextlib
import dataclasses
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shell_build  # noqa: E402
from shell_build import APP_ID, BuildError  # noqa: E402

ANDROID = ROOT / "shells" / "android"
DESKTOP = ROOT / "shells" / "desktop"
A = "{http://schemas.android.com/apk/res/android}"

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


def refused(what, *args) -> str:
    """The message of the refusal, or nothing when it went through."""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            what(*args)
    except BuildError as exc:
        return str(exc)
    return ""


def code_of(file: Path) -> str:
    """Without comments: those may name what the code must not do. "image/*" and "*/*" start none."""
    text = file.read_text(encoding="utf-8")
    return re.sub(r"(?<![\w*])/\*.*?\*/|(?<![:\"'/])//[^\n]*", "", text, flags=re.S)


# --- 1. the rules -------------------------------------------------------------

def test_rules() -> None:
    print("addresses, codes and links")
    node = shutil.which("node")
    if node is None:
        print("  [SKIP] Node.js is not installed: the desktop's own tests did not run")
    else:
        done = subprocess.run([node, "--test", *map(str, sorted((DESKTOP / "test").glob("*.test.js")))],
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        ran = re.search(r"^\S+ pass (\d+)$", done.stdout, re.M)
        check("the desktop's own tests pass", done.returncode == 0 and ran and int(ran[1]) >= 10,
              (done.stdout + done.stderr)[-1500:])
    java = (ANDROID / "src" / "test" / "java" / "app" / "own" / "shell" / "RulesTest.java").read_text(encoding="utf-8")
    cases = json.loads((ROOT / "shells" / "address-cases.json").read_text(encoding="utf-8"))
    kinds = {kind for kind, what in cases.items() if isinstance(what, list)}
    check("Java reads every kind of case", kinds == set(re.findall(r'cases\("(\w+)"\)', java)), str(kinds))
    print("  [SKIP] the Java tests, lint and the app itself: "
          "those need Google's tools and run in every `python scripts/shell_build.py android`")


# --- 2. what they must never do -----------------------------------------------

def test_android() -> None:
    print("the Android app")
    main = ANDROID / "src" / "main"
    manifest = ET.parse(main / "AndroidManifest.xml").getroot()
    app = manifest.find("application")
    check("asks for the microphone and the network, and nothing else",
          {one.get(f"{A}name") for one in manifest.iter("uses-permission")} == shell_build.PERMISSIONS)
    check("nothing of it goes into a backup",
          app.get(f"{A}allowBackup") == "false" and app.get(f"{A}fullBackupContent") == "false")
    rules = ET.parse(main / "res" / "xml" / "keep_here.xml").getroot()
    everything = {"root", "file", "database", "sharedpref", "external"}
    check("nor to the next phone", app.get(f"{A}dataExtractionRules") == "@xml/keep_here" and all(
        {one.get("domain") for one in rules.find(way)} == everything and {one.tag for one in rules.find(way)} == {"exclude"}
        for way in ("cloud-backup", "device-transfer")))
    network = ET.parse(main / "res" / "xml" / "network.xml").getroot()
    check("http to nowhere", app.get(f"{A}networkSecurityConfig") == "@xml/network"
          and [(one.tag, dict(one.attrib)) for one in network] == [("base-config", {"cleartextTrafficPermitted": "false"})]
          and app.get(f"{A}usesCleartextTraffic") is None)
    debug = ET.parse(ANDROID / "src" / "debug" / "res" / "xml" / "network.xml").getroot()
    check("but in a debug build to the phone itself",
          debug.find("base-config").get("cleartextTrafficPermitted") == "false"
          and {one.text for one in debug.iter("domain")} == {"localhost", "127.0.0.1"}
          and all(one.get("includeSubdomains") == "false" for one in debug.iter("domain")))
    open_to_all = [one.get(f"{A}name") for one in app if one.get(f"{A}exported") == "true"]
    check("one door from outside", open_to_all == [".MainActivity"]
          and [dict(one.attrib) for one in app.iter("data")] == [{f"{A}host": "pair", f"{A}scheme": "ownapp"}])
    switches = {one.get(f"{A}name"): one.get(f"{A}value") for one in app.iter("meta-data")}
    check("Google hears nothing about what is opened", switches == {
        "android.webkit.WebView.MetricsOptOut": "true", "android.webkit.WebView.EnableSafeBrowsing": "false"})
    check("the manifest does not make it a debug build", app.get(f"{A}debuggable") is None)

    code = code_of(main / "java" / "app" / "own" / "shell" / "MainActivity.java")
    for name, words in {
        "no bridge for the page": ("addJavascriptInterface", "addWebMessageListener", "WebMessagePort"),
        "a wrong certificate is never accepted": (".proceed(",),
        "a recording goes on when the app is not in front": ("web.onPause", "pauseTimers", "void onPause"),
    }.items():
        check(name, not [word for word in words if word in code])
    for name, line in {
        "no files": "setAllowFileAccess(false)", "no content of other apps": "setAllowContentAccess(false)",
        "no place": "setGeolocationEnabled(false)", "no http in a page": "MIXED_CONTENT_NEVER_ALLOW",
        "developer tools only in a debug build": "setWebContentsDebuggingEnabled(debug)",
    }.items():
        check(name, line in code)
    chooser = code.split("boolean onShowFileChooser(", 1)[1].split("public boolean onConsoleMessage", 1)[0]
    check("files only for the bot's own page", "view != web || !Links.isOwn(address, view.getUrl())" in chooser)
    check("an earlier question is answered before the next", chooser.index("picked(null)") < chooser.index("picking = callback"))
    check("the page always hears how it ended", code.count("picking = null;") == 1
          and "callback.onReceiveValue(files)" in code.split("picking = null;", 1)[1][:80]
          and "picked(null);" in code.split("void drop()", 1)[1].split("\n    }\n", 1)[0]
          and code.count("startActivityForResult(") == 2)
    check("only a field for pictures gets the picker with nothing else", 'pictures ? "image/*" : "*/*"' in code
          and 'allMatch(one -> one.startsWith("image/"))' in code and "asked.length > 0" in code)
    check("a picker can't give it a file of our own", '!"content".equals(one.getScheme())' in code)


def test_desktop() -> None:
    print("the desktop app")
    package = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    check("needs no packages", not [key for key in package if "ependencies" in key or key == "scripts"], str(package))
    main = code_of(DESKTOP / "main.js")
    check("everything in the sandbox", "app.enableSandbox()" in main
          and not re.search(r"(?:sandbox|contextIsolation|webSecurity): false|no-sandbox", main))
    check("no Node for a page", "nodeIntegration: true" not in main and "nodeIntegrationIn" not in main
          and "webviewTag" not in main)
    window = main.split("new BrowserWindow(", 1)[1].split("watchPage(", 1)[0]
    check("no bridge for the page of the bot", main.count("preload:") == 1 and "preload" not in window)
    check("the own screens can do two things", set(re.findall(r"^  (\w+): \(", code_of(DESKTOP / "preload.js"), re.M))
          == {"act", "onState"})
    check("they load nothing from outside", not re.search(
        r"https?://", re.sub(r'"[^"]*example\.ts\.net[^"]*"|>[^<]*<', "", (DESKTOP / "local" / "page.html").read_text(encoding="utf-8")))
        and "Content-Security-Policy" in (DESKTOP / "local" / "page.html").read_text(encoding="utf-8"))
    check("a wrong certificate is never accepted",
          "certificate-error" not in main and "setCertificateVerifyProc" not in main and "ignore-certificate" not in main)
    check("developer tools only behind the switch for tests",
          len(re.findall(r"devTools: TEST\b", main)) == main.count("devTools:") == 2)


# --- 3. the same on both ------------------------------------------------------

def test_same() -> None:
    print("both say the same")
    package = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    gradle = (ANDROID / "build.gradle").read_text(encoding="utf-8")
    texts = {one.get("name"): one.text for one in ET.parse(
        ANDROID / "src" / "main" / "res" / "values" / "strings.xml").getroot()}
    check("one version", shell_build.android_version() == package["version"]
          and re.fullmatch(r"\d+(\.\d{1,2}){2}", package["version"]), package["version"])
    check("one name", texts["app_name"] == package["productName"])
    check("one id", re.findall(r'(?:applicationId|namespace) = "([^"]+)"', gradle) == [APP_ID, APP_ID]
          and package["desktopName"] == shell_build.DESKTOP_FILE)
    link = (ROOT / "app" / "src" / "lib" / "shell.ts").read_text(encoding="utf-8")
    check("the page's button opens this app", f'PACKAGE = "{APP_ID}"' in link and "intent://pair?" in link and "scheme=ownapp;" in link)
    screens = (DESKTOP / "local" / "page.html").read_text(encoding="utf-8") + (DESKTOP / "local" / "page.js").read_text(encoding="utf-8")
    spoken = " ".join(re.sub(r"</?code>", "", screens).split())
    here_only = {"app_name", "no_app_for_link", "no_app_to_pick"}
    missing = [name for name, text in texts.items() if name not in here_only
               and not all(part.strip() in spoken for part in text.replace("\\'", "'").split("\\n"))]
    check("the same words on the own screens", not missing, str(missing))
    paths = [re.sub(r"[\s,]+", " ", d).strip() for d in re.findall(
        r'\bd="([^"]+)"', shell_build.ICON.read_text(encoding="utf-8"))]
    mark = re.sub(r"[\s,]+", " ", (ANDROID / "src" / "main" / "res" / "drawable" / "mark.xml").read_text(encoding="utf-8"))
    check("the same icon", paths and all(d in mark for d in paths), str(paths))


def test_no_binaries() -> None:
    print("nothing that can't be read")
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "shells"],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.split()
    kinds = {".java", ".gradle", ".properties", ".xml", ".json", ".js", ".html", ".css"}
    odd = [name for name in listed if Path(name).suffix not in kinds or Path(name).name.startswith("gradlew")]
    check("only source files", listed and not odd, str(odd))
    ignored = subprocess.run(["git", "check-ignore", *(f"shells/android/{name}" for name in (
        "x.apk", "x.jks", "x.keystore", "local.properties", "build/x", ".gradle/x"))],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.split()
    check("keys, apps and what a build leaves are ignored", len(ignored) == 6, str(ignored))


# --- 4. the build script ------------------------------------------------------

def test_pins() -> None:
    print("downloads")
    makers = {"github.com", "services.gradle.org", "dl.google.com"}
    for name, pin in shell_build.PINS.items():
        at = urlsplit(pin.url)
        number = re.search(r"\d+(\.\d+)*", pin.folder)[0]
        known = number in pin.url or name == "sdk-tools"    # Google counts those differently
        check(f"{name} is pinned", at.scheme == "https" and at.hostname in makers and known
              and re.fullmatch(r"[0-9a-f]{64}", pin.sha256), pin.url)
    gradle = (ANDROID / "build.gradle").read_text(encoding="utf-8")
    wanted = re.findall(r'(?:version|Implementation) "([^"]+)"', gradle)
    check("and so is what Gradle gets", len(wanted) == 3
          and all(re.fullmatch(r"(?:[\w.-]+:[\w.-]+:)?\d[\d.]*", one) for one in wanted), str(wanted))
    check("with the same Android tools", f'buildToolsVersion = "{shell_build.BUILD_TOOLS}"' in gradle
          and f"platforms;android-{re.search(r'compileSdk = (\d+)', gradle)[1]}" in shell_build.SDK_PACKAGES)


def zipped(at: Path, *items: tuple[str, int]) -> Path:
    with zipfile.ZipFile(at, "w") as packed:
        for name, mode in items:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            packed.writestr(info, "content")
    return at


def test_download(tmp: Path) -> None:
    good = zipped(tmp / "good.zip", ("tool-1/bin/run", 0o100755), ("tool-1/notes", 0o100644))
    pin = shell_build.Pin("tool-1", good.as_uri(), hashlib.sha256(good.read_bytes()).hexdigest(), "tool-1")
    ready = shell_build.cache_dir() / "tool-1"
    check("another file than the pinned one is refused",
          "Nothing was unpacked" in refused(shell_build.fetch, dataclasses.replace(pin, sha256="0" * 64)) and not ready.exists())
    check("and so is one with something else in it",
          refused(shell_build.fetch, dataclasses.replace(pin, inside="tool-2")) and not ready.exists())
    with contextlib.redirect_stdout(io.StringIO()):
        got = shell_build.fetch(pin)
    check("a good one is unpacked, and what may run still may",
          got == ready and os.access(got / "bin" / "run", os.X_OK) and not os.access(got / "notes", os.X_OK))
    good.unlink()
    check("and is not downloaded again", shell_build.fetch(pin) == ready)
    check("nothing is left behind", [p.name for p in ready.parent.iterdir()] == ["tool-1"])

    for n, (name, mode) in enumerate((("../out", 0o100644), ("/tmp/out", 0o100644), ("a/link", 0o120777))):  # portability: ok
        bad = zipped(tmp / f"bad{n}.zip", (name, mode))
        check(f"a zip with {name} in it is refused", refused(shell_build.unpack, bad, tmp / f"bad{n}"))
    evil = tmp / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        tar.addfile(tarfile.TarInfo("../out"))
    try:
        shell_build.unpack(evil, tmp / "evil")
        stopped = False
    except tarfile.TarError:
        stopped = True
    check("a tar that leaves its folder is refused", stopped and not (tmp / "out").exists())


BADGING = f"""package: name='{APP_ID}' versionCode='10000' versionName='VERSION' compileSdkVersion='36'
uses-permission: name='android.permission.INTERNET'
uses-permission: name='android.permission.RECORD_AUDIO'
uses-permission: name='android.permission.MODIFY_AUDIO_SETTINGS'
application-label:'Own app'
application-icon-160:'res/x.xml'
"""


def test_badging() -> None:
    print("what the finished app says about itself")
    good = BADGING.replace("VERSION", "1.2.3")
    check("a good one passes", not refused(shell_build.check_badging, good, "1.2.3"))
    for name, said in {
        "another version": good.replace("1.2.3", "1.2.4"),
        "another app": good.replace(APP_ID, "app.other"),
        "one that asks for more": good + "uses-permission: name='android.permission.CAMERA'\n",
        "one that asks for more on some phones": good + "uses-permission-sdk-23: name='android.permission.CAMERA'\n",
        "one that asks for less": good.replace("uses-permission: name='android.permission.RECORD_AUDIO'\n", ""),
        "a debug build": good + "application-debuggable\n",
        "one without an icon": good.replace("application-icon-160:'res/x.xml'\n", ""),
    }.items():
        check(f"{name} is refused", refused(shell_build.check_badging, said, "1.2.3"))


def fake_tools(tmp: Path) -> shell_build.AndroidTools:
    """Tools that write down how they were called, and do the least that works."""
    calls = tmp / "calls"
    copy = 'for last; do :; done; '
    tools = {
        "gradle/bin/gradle": 'mkdir -p build/outputs/apk/release; echo made > build/outputs/apk/release/x-unsigned.apk; ls ..>"$CALLS.seen"',
        "jdk/bin/keytool": 'while [ $# -gt 0 ]; do [ "$1" = -keystore ] && { shift; echo "key $$" > "$1"; }; shift; done',
        f"sdk/build-tools/{shell_build.BUILD_TOOLS}/zipalign": f'{copy}cp "$2" "$last"',
        f"sdk/build-tools/{shell_build.BUILD_TOOLS}/apksigner": copy + (
            '[ "$1" = verify ] && { echo "Signer #1 certificate SHA-256 digest: abc"; exit; }\n'
            '[ -e "$CALLS.fail" ] && { echo "no signature today" >&2; exit 1; }\n'
            'cat "$last" "$3" > "${13}"'),
        f"sdk/build-tools/{shell_build.BUILD_TOOLS}/aapt2": 'cat "$CALLS.badging"',
    }
    for name, does in tools.items():
        file = tmp / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f'#!/bin/sh\necho "$0 $*" >> "$CALLS"\n{does}\n', encoding="utf-8")
        file.chmod(0o755)
    Path(f"{calls}.badging").write_text(BADGING.replace("VERSION", shell_build.android_version()), encoding="utf-8")
    return shell_build.AndroidTools(tmp / "jdk", tmp / "gradle", tmp / "sdk", {"CALLS": str(calls)})


def test_android_build(tmp: Path) -> None:
    print("building for Android, with made-up tools")
    tools = fake_tools(tmp)
    calls = tmp / "calls"
    out, keys = tmp / "shells", shell_build.key_dir()
    real = shell_build.android_tools, shell_build.in_worktree
    said = io.StringIO()

    def build() -> Path:
        with contextlib.redirect_stdout(said):
            return shell_build.build_android(out)

    try:
        shell_build.android_tools = lambda: tools
        shell_build.in_worktree = lambda: True
        apk = build()
        about = json.loads((out / "own-app.json").read_text(encoding="utf-8"))
        packed = apk.read_bytes()
        check("the app and a note about it", apk == out / "own-app.apk" and about == {
            "version": shell_build.android_version(), "bytes": len(packed), "sha256": hashlib.sha256(packed).hexdigest()})
        check("nothing else", sorted(p.name for p in out.iterdir()) == ["own-app.apk", "own-app.json"])
        check("the cases come along for the tests", "address-cases.json" in Path(f"{calls}.seen").read_text(encoding="utf-8"))
        gradle = next(line for line in calls.read_text(encoding="utf-8").splitlines() if "bin/gradle" in line)
        check("Gradle runs the tests and lint, and nothing of it stays running",
              all(word in gradle for word in ("--no-daemon", "--max-workers=2", "testReleaseUnitTest", "lintRelease")))
        check("a worktree never makes the real key", not keys.exists() and "can't update the real one" in said.getvalue())
        build()
        check("and has another one every time", apk.read_bytes() != packed)

        shell_build.in_worktree = lambda: False
        build()
        first = (keys / "android.p12").read_bytes()
        password = (keys / "password").read_text(encoding="utf-8")
        check("the main checkout makes one, for this user alone", first and len(password) > 30
              and keys.stat().st_mode & 0o777 == 0o700
              and all((keys / name).stat().st_mode & 0o777 == 0o600 for name in ("android.p12", "password"))
              and sorted(p.name for p in keys.iterdir()) == ["android.p12", "password"])
        packed = build().read_bytes()
        check("and keeps it", (keys / "android.p12").read_bytes() == first and first in packed)
        check("its password is on no command line and is not shown",
              password not in calls.read_text(encoding="utf-8") and password not in said.getvalue())

        Path(f"{calls}.fail").touch()
        check("a build that fails says why", "no signature today" in refused(shell_build.build_android, out))
        Path(f"{calls}.fail").unlink()
        with Path(f"{calls}.badging").open("a", encoding="utf-8") as file:
            file.write("uses-permission: name='android.permission.CAMERA'\n")
        check("one that asks for more too", "CAMERA" in refused(shell_build.build_android, out))
        check("and the one before stays", apk.read_bytes() == packed)

        (keys / "password").unlink()
        check("half a key is an error and not a new key", "backup" in refused(shell_build.build_android, out)
              and (keys / "android.p12").read_bytes() == first and not (keys / "password").exists())
        (keys / "password").write_text("mine", encoding="utf-8")
        with contextlib.suppress(OSError), contextlib.redirect_stdout(said):
            shell_build.make_key(tools, shell_build.Key(keys / "android.p12", keys / "password"))
        check("a key that is there is never overwritten", (keys / "android.p12").read_bytes() == first
              and (keys / "password").read_text(encoding="utf-8") == "mine")
        check("no scratch folder stays", not list(shell_build.cache_dir().glob(f"{shell_build.SCRATCH_PREFIX}*")))
    finally:
        shell_build.android_tools, shell_build.in_worktree = real


def test_desktop_install(tmp: Path) -> None:
    print("installing on the desktop, with a made-up Electron")
    electron = shell_build.cache_dir() / shell_build.PINS["electron"].folder
    (electron / "resources").mkdir(parents=True)
    (electron / "resources" / "default_app.asar").write_text("x", encoding="utf-8")
    (electron / "electron").write_text("#!/bin/sh\n", encoding="utf-8")
    (electron / "electron").chmod(0o755)

    real, before = shell_build.in_worktree, dict(os.environ)
    offer, offered = shell_build.offer_address, []
    said = io.StringIO()

    def run(what) -> None:
        with contextlib.redirect_stdout(said):
            what()

    try:
        shell_build.in_worktree = lambda: True
        shell_build.offer_address = offered.append
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
            os.environ.pop(name, None)
        check("a worktree does not install for real", "worktree" in refused(shell_build.install_desktop))
        check("nor remove", "worktree" in refused(shell_build.uninstall_desktop))

        os.environ |= {"XDG_DATA_HOME": str(tmp / 'da"ta $x'), "XDG_CONFIG_HOME": str(tmp / "config")}
        where = shell_build.places()
        where.settings.parent.mkdir(parents=True)
        where.settings.write_text("{}", encoding="utf-8")
        run(shell_build.install_desktop)
        now = where.home / "current"
        inside = now / "resources"
        check("Electron with our files in it", os.access(now / "own-app", os.X_OK) and not (now / "electron").exists()
              and sorted(p.name for p in inside.iterdir()) == ["app"]
              and {"main.js", "rules.js", "package.json", "local"} <= {p.name for p in (inside / "app").iterdir()}
              and not (inside / "app" / "test").exists())
        check("the download itself stays whole", (electron / "electron").exists()
              and (electron / "resources" / "default_app.asar").exists())
        entry = where.entry.read_text(encoding="utf-8")
        check("a menu entry that finds it", where.entry.name == f"{APP_ID}.desktop"
              and f"Icon={APP_ID}\n" in entry and f"StartupWMClass={APP_ID}\n" in entry
              and 'da\\\\"ta \\\\$x' in entry, entry)
        if tool := shutil.which("desktop-file-validate"):
            done = subprocess.run([tool, str(where.entry)], capture_output=True, text=True, timeout=30)
            check("which the desktop's own check accepts", done.returncode == 0, done.stdout)
        else:
            print("  [SKIP] desktop-file-validate is not installed: the menu entry was not checked with it")
        check("an icon", where.icon.read_bytes() == shell_build.ICON.read_bytes())
        check("the address of this machine is only offered", offered == [where.settings])
        check("it says how to remove it", "--uninstall" in said.getvalue())

        # These all fall in one second, and then only the random end of a name puts them in order.
        with mock.patch.object(shell_build.secrets, "token_hex", side_effect=["fffffd", "fffffe", "ffffff"]):
            for _ in range(3):
                run(shell_build.install_desktop)
        kept = [p for p in (where.home / "builds").iterdir()]
        check("an update keeps the one before, and no more", len(kept) == 2 and now.resolve() in kept)

        (where.home / "mine").write_text("x", encoding="utf-8")
        run(shell_build.uninstall_desktop)
        check("removing takes away what it made and nothing else",
              [p.name for p in where.home.iterdir()] == ["mine"] and not where.entry.exists()
              and not where.icon.exists() and where.settings.exists())
        run(shell_build.uninstall_desktop)
        check("twice is no problem", "It was not installed." in said.getvalue())
    finally:
        shell_build.in_worktree, shell_build.offer_address = real, offer
        os.environ.clear()
        os.environ |= before


def main() -> int:
    test_rules()
    test_android()
    test_desktop()
    test_same()
    test_no_binaries()
    test_pins()
    test_badging()
    if sys.platform != "linux":
        print("  [SKIP] the build script is for Linux: downloads, keys and installing were not tested")
    else:
        before = dict(os.environ)
        with tempfile.TemporaryDirectory(prefix="shells-test-") as folder:
            tmp = Path(folder)
            os.environ |= {"XDG_CACHE_HOME": str(tmp / "cache"), "XDG_CONFIG_HOME": str(tmp / "keys")}
            try:
                for test in (test_download, test_android_build, test_desktop_install):
                    own = tmp / test.__name__
                    own.mkdir()
                    test(own)
            finally:
                os.environ.clear()
                os.environ |= before
    print(f"\n{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
