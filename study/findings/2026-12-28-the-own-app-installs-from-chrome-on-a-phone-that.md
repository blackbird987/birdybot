+++
id = "2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that"
title = "The own app installs from Chrome on a phone that refuses its APK"
date = "2026-12-28"
status = "stands"
question = "Can the owner's phone get the own app when its policy refuses the APK?"
verdict = "Yes, from Chrome. The policy of that phone refuses an APK from outside the Play Store (2026-12-27), and the page installed from Chrome works on it (the owner, 2026-12-28)."
supersedes = ["2026-12-27-a-phone-s-policy-can-refuse-an-apk-from-outside"]
+++
The bot hands out a signed APK of the own app (`docs/design/shells.md`). On the first
real phone, on 2026-12-27, Android refused to install it, with the dialog of a device
policy: the action is not allowed, ask the administrator. It was not the warning about
an unknown source, which the owner could have allowed. The APK was never opened, so this
says nothing about a fault in the app. The policy is the administrator's to change, and
we do not work around it.

The other way is the page installed from Chrome (`docs/design/own-app.md`, section 4).
The owner did that on the same phone and reported on 2026-12-28 that it is installed and
works. They use it since. It was put there from the page as it was before it had a
manifest (v0.102.63 brought that), so what Chrome made may be a shortcut and not an app
of its own.

A private test in the Play Store, which costs 25 dollars and passes Google's review, is
not needed for this phone.

What this does not establish: whether that phone lets Chrome install the page as an app
now that it has a manifest, because installing it again was not tried. Nor whether other
phones with a policy do the same. That it works is the owner's report, nobody looked at
the phone. The microphone, the keyboard, the photo picker and the camera were not
reported on, and in the APK all of them are still untested.
