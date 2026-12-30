# The installed apps

`shells/` holds the own app as something to install: one app for Android and one for the
Linux desktop. Both are thin. The screens, the login and every rule about sessions stay
on the bot's server (`app/`, `app-server.md`), and a shell shows them in a window that is
not a browser. A change to `app/` reaches both with a restart of the bot. A new version of
a shell is only needed when the shell itself changes.

The owner asked for this on 2026-12-25: an app and no web page, on the phone and on the
PC, on the way out of Discord (`own-app.md`).

- `shells/address-cases.json`: what an address, a link and a code turn into. Both apps
  are tested on the same list.
- `shells/android/`: Java, one activity, one WebView. `Address` and `Links` are the
  rules, without any Android in them. `Screens` draws the app's own screens and
  `MainActivity` does the rest.
- `shells/desktop/`: Electron. `rules.js` and `settings.js` have no Electron in them,
  `main.js` is the window (its test gives it a made-up Electron), `local/` the app's own
  screens and `preload.js` what those may ask for.
- `scripts/app_build.py`: how a finished build gets its place and the old ones go
  (`scratch_in`, `go_live`), the same for the screens and for the desktop app.
- `scripts/shell_build.py`: gets the tools, builds, tests, signs and installs.
- `scripts/test_shells.py`: everything that can be checked without a download.

## Use

```bash
python scripts/shell_build.py android              # on the bot's machine, once per version
python scripts/shell_build.py desktop --install    # on the PC it should run on
```

The first puts a signed APK in the data folder, and from then on the bot hands it out:
**Devices and apps** in the browser on the phone has the download, under "Or download
it", and a second button that opens the app with the address and a code filled in. The
first thing it offers there is to install the page from Chrome, which is no shell and
needs nothing from this folder (`own-app.md`, section 4). The second puts "Own app" in
the menu, for this user. It fills in the address when the bot runs on the same machine.
The code for the login comes from a device that is in, or from `/app pair`.

Updating is the same command again. The phone keeps its login, because the new APK has
the same key. An open desktop app stays the old version until it is started again.

## Rules that must hold

1. **An address is `https://<name>.ts.net`, with a port if need be, and nothing else.** No
   plain http, no other name, no name that only ends the same way, no user name in front.
   A code opens the owner's sessions, so a shell that can be talked into another address
   gives them away. http on this machine itself is for tests: a debug build on Android,
   the switch `--own-app-test` on the desktop.
2. **A new address is always asked about, with its host in full**, the first one as well.
   Any web page can make a link `ownapp://pair?...`, and it does no more than fill in the
   question. Nothing is saved and nothing loads before "Connect". An address that
   `shell_build.py` found on this machine is kept as `offered` and not as `address`, so
   that one is asked about too.
3. **The two apps make the same thing of the same text.** Every case goes in
   `address-cases.json`, never in one app's own test. In Java the patterns spell out
   `[Hh][Tt]...` and do not use `CASE_INSENSITIVE`: on a phone that flag also takes letters
   from other alphabets, on a PC it does not, so the test would pass and the phone would
   differ.
4. **The page gets nothing from the shell.** No `addJavascriptInterface`, no preload in the
   window with the page, no Node. What the shell can do by itself, a page that was
   taken over could do too. The page knows it is in a shell from ` OwnApp/<version>` at
   the end of the browser's name and from nothing else (`app/src/lib/shell.ts`). The
   desktop's own screens do have a preload, live in a view and a session of their own and
   never load anything but their own file.
5. **Only the bot's own origin stays inside**, compared as scheme, host and port, never as
   the beginning of a text. http, https and discord links go to the browser or to
   Discord. Everything else does nothing. A redirect to somewhere else means that it is
   not the bot that answers.
6. **A bad certificate is refused, without a way past it.**
7. **The microphone is the only thing the page may use by itself**, for the own origin only.
   On the desktop also copying to the clipboard. The page does not get the camera, the
   location or notifications, also not when it asks for them together with the microphone.
   **Files and pictures are what the owner picks**: a file field opens the picker or the camera app of
   the phone, and the page gets what comes back and can't look further. A field that asks
   for pictures only gets the picker with only those, any other gets every file, because
   Android greys out what it has no type for (most code) when it is given a list. That takes no
   permission, so none is asked for. The page is always told how it ended, also after
   Cancel and when it is taken away, because a page that waits can't ask again. A picker
   can be any app, so only something that an app hands out (`content://`) is passed on and
   never a path, which could be the shell's own files.
8. **No key, no address and no name in the repo.** It is public. The address is in the
   phone's own settings, the key in `~/.config/own-app/`.
9. **Nothing but the owner takes away a screen where they type an address or are asked
   about one** (`asking()` in both apps). Behind it the page can arrive, fail or crash.
   The rest of the app follows once they are done with that screen.
10. **The version is the same in both** (`build.gradle` and `package.json`), and goes up with
    every APK that is handed out. The page compares it with the one the bot has to say that
    there is an update, and Android refuses one that is lower.

## The signing key

Android updates an app only with one that has the same signature. `shell_build.py` makes
the key at the first build in the main checkout, in `~/.config/own-app/` (`android.p12` and
`password`, for this user alone), and never overwrites it.

- **Make a backup of that folder.** Without the key an update means: remove the app,
  install the new one, connect again. Nothing else is lost, the sessions are on the bot.
- **Half a key stops the build.** Making a new one would look like it works and then fail
  on the phone.
- **A worktree signs with a key that is thrown away**, so a build step never touches the
  real one. Such an APK cannot update the real app and is never handed out: it goes
  into the worktree's own data folder.
- The password is in a file and never on a command line, which the whole machine can read.

## Tools and pins

Nothing that is built or downloaded is in the repo: no APK, no `gradlew`, no
wrapper jar, no picture other than SVG and Android's own XML. Tools go to
`~/.cache/own-app-build/`, about 1 GB for Android. Every download has a version and a
SHA-256 in `PINS`, checked before anything is unpacked. The packages of the Android SDK
come through Google's `sdkmanager`, which checks them itself.

What Gradle fetches (the Android plugin and two test libraries) has an exact version and
no checksum in the repo. The app itself has no library at all: what is in the APK is our
own code. The build tool adds the Kotlin library to every app by itself, which was 98% of
the APK, and `gradle.properties` keeps that out.

To bump one: change the version and the SHA-256 in `PINS` (the comment above each pin says
where its maker lists it), or the version in `build.gradle`, then run both builds. The Android
plugin says which Gradle and which JDK it needs. The folder in the cache has the version in
its name, so an old one can simply be deleted.

- **Electron needs regular updates.** It is a whole browser, and nothing updates it but
  this pin. The page only comes from the bot, but it shows texts from everywhere. Look at
  https://releases.electronjs.org/ at least every two months: only the newest three major
  versions get security updates.
- **Android's WebView updates itself** through the Play Store, so the APK does not age that
  way. `targetSdk` has to follow in time: a new Android refuses apps that target a very old
  one.
- `lint` counts every warning as an error, except the ones about newer versions. Those
  would break an unchanged build on some morning.

## Android: why it is like this

- **A new WebView for every address and every try.** An old one can still show an error
  page, or another bot's page in its history.
- **`onPause` does not pause the page.** That would cut a recording off for every dialog on
  top. Android itself takes the microphone away when the app is in the background or the
  screen goes off. That is why the screen stays on while the app records: Android tells which
  recordings are going on but not of whom, so the app only looks after it gave the page the
  microphone once.
- **Back** closes a sheet, then goes to the page before, then puts the app in the
  background. It never closes it. The page is asked whether it had a sheet open, and when
  it does not answer within half a second the app goes to the background anyway.
- **Bars, camera and keyboard become space around the page**, and the page is told that there
  is none of them. Otherwise newer WebViews make room a second time.
- **The renderer can be taken away** when the phone is short of memory. The page then opens
  again where it was, once. A page that crashes, or is taken away twice in half a minute,
  gets a screen with "Try again".
- **The camera writes into a new photo** that the app made for it in the phone's own
  collection. That needs no permission since Android 10, and the photo stays there like any
  other. After Cancel the empty one is taken away. The page asks for the camera and for
  photos apart, because one field for both shows only photos on newer phones (`own-app.md`).
- **No backup to Google or to a new phone** (`allowBackup`, `keep_here.xml`), because the
  login is in there. A new phone gets its own.
- A code from a pairing link goes along again with "Try again", so a bot that was away for a
  moment does not cost a new one. It is only in memory: the place that Android keeps for the
  app is never a pairing link.

## Desktop: why it is like this

- **Electron and not Tauri.** Tauri uses WebKitGTK on Linux, and that has no microphone that
  can be relied on.
- **Released as it is**: Electron's own files with ours next to them. No packager, no
  `node_modules`. The fuses are not flipped, so somebody who can start programs as the owner
  can start this one as plain Node. That person can read the login from the disk already.
- **The name of the menu entry is the id of the app** (`app.own.shell.desktop`, and
  `desktopName` in `package.json`). Plasma on Wayland finds the icon with that.
- **Two builds stay installed**, since an open app runs from the one before.
- **One window for every address and every try**, unlike on Android. So what the page of a bot
  that was changed for another one leaves behind goes out of the history when the new one is
  there, and until then nothing that the old page does counts as an arrival. "Try again" goes
  back to where the page was, or to the code that did not get there.
- Ctrl+R loads the page again, Ctrl+L changes the address, Alt with the arrows goes back and
  forward. There is no menu bar, no spelling checker (it gets its word lists from Google)
  and nothing for developers without the test switch.
- `--uninstall` removes only what the install made. Settings and login stay.

On Android a new pairing link changes the address, or "Change address" on the screen that
says that the bot can't be reached.

## Android's own rules for apps from outside the Play Store

As of 2026-12-25 (https://developer.android.com/developer-verification and its FAQ):

- Google wants every developer of an app on a certified phone to be registered, worldwide
  from 2027 on. No date per country was found.
- After that an app of somebody who is not registered needs the "advanced flow" on the phone:
  a setting that takes one wait of 24 hours, and it counts for updates too.
- `adb install` over a cable does not fall under it.
- There is a free, limited account for people who only make apps for a few devices of their
  own. When the date comes, that or the advanced flow is the choice. The key stays the same.

A phone can also refuse on its own. With a work or school profile, or a device policy, its
administrator can close it to every app from outside the Play Store. Android then says that
the action is not allowed. This happened on the first real phone (2026-12-27,
`study/findings/2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that.md`). It is the
administrator's to change and we do not work around it: such a phone gets the page from
Chrome, which works on that one.

## Checking it by hand

```bash
python scripts/test_shells.py                          # no download, no Gradle
python scripts/shell_build.py android --out /tmp/apk   # from a worktree: a throwaway key
python scripts/shell_build.py desktop --out /tmp/desk
python scripts/test_app_server.py --serve 8092
XDG_CONFIG_HOME=/tmp/profile /tmp/desk/current/own-app --own-app-test
```

With `--own-app-test` the address `http://127.0.0.1:8092` is good. To drive the window from a
script, start it with `--remote-debugging-port` and connect Playwright to that
(`connectOverCDP`). Its own way of starting Electron hangs here. Under `xvfb-run` it never
shows on the owner's screen.

`--install` from a worktree is refused for the owner's real home folder.

## What was tried, and what was not

Tried on 2026-12-25, on the owner's kind of desktop:

- **Desktop:** the real app under Xvfb against the invented bot. First start, pairing, the
  microphone given and the camera refused, links to outside, a redirect to somewhere else,
  the bot away and back, a page that crashed, the window's size after a restart, and that
  Electron's sandbox is on. `--install` twice in a made-up home folder.
- **Desktop, pictures (2026-12-28):** the picture button asks for files, two of them were sent
  and shown, and that needs nothing from the permission rules. The files were handed over by
  the script, because the system's own dialog would have opened on the owner's screen.
- **Android:** the build, the rules on the JVM with the same cases as the desktop app,
  `lint`, the signature, the permissions and the merged manifest.

Not tried:

- **The APK has never run on anything.** The first real phone refused the install through a
  device policy (2026-12-27), so Android never got as far as opening it. This machine has no hardware support for a virtual
  phone (it is off in the BIOS), and one without it got nowhere: 3 minutes of processor time
  in 13, and Android had not started. So the first phone that takes it is the test of
  the install itself, the microphone, the keyboard, Back, files, the pairing link and what
  happens after the app was in the background for long.
- **Wayland.** Xvfb is X11. The icon in the task bar, sharp text on a scaled screen and the
  place of the window can differ.
- A real microphone on the desktop: under Xvfb it was Chromium's made-up one.
- Updating an installed APK with a newer one.
- **The picker and the camera in the APK** (2026-12-28): built and checked by `lint` only. The
  first thing to look at is whether a picked photo arrives, because the web view may not open
  `content://` by itself (`setAllowContentAccess(false)`) and gets it from the file field.
  The same goes for a picked file (1.2.0, 2026-12-30). An older APK opens the picker with
  only pictures under "File" too.

