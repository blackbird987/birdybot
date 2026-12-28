+++
id = "2026-12-27-a-phone-s-policy-can-refuse-an-apk-from-outside"
title = "A phone's policy can refuse an APK from outside the Play Store"
date = "2026-12-27"
status = "superseded"
question = "Can the owner's phone install the own app as an APK that the bot hands out?"
verdict = "Not on the first real phone (2026-12-27): Android refused with its message that the administrator does not allow it, before the app was opened. That is the administrator's to change, and we do not work around it. The page can be installed from Chrome instead, which is not tried on that phone yet."
superseded_by = ["2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that"]
+++
The bot hands out a signed APK of the own app (`docs/design/shells.md`). On the first
real phone, on 2026-12-27, Android refused to install it. The dialog was the one for a
device policy: the action is not allowed, ask the administrator. It was not the warning
about an unknown source, which the owner could have allowed. The APK was never opened, so
this says nothing about a fault in the app.

What was done instead: the page can be installed from Chrome (`docs/design/own-app.md`,
section 4). Google Play puts such a page on the phone, so a policy against apps from
elsewhere may not count for it. If no app can be made, Chrome leaves a shortcut on the
home screen with its own mark on the icon, so an icon alone does not prove that the
install went through. The other way that was considered is a private test in the Play
Store, which costs 25 dollars and passes Google's review.

Checked on 2026-12-27 with desktop Chrome that pretended to be a phone, against the test
server behind https: Chrome offered the install on the first visit, without a service
worker. It installed the page, which opened in a window of its own and was connected
without a new code. After a no, Chrome made a new offer at once.

What this does not establish: whether the install from Chrome or a private test in the
Play Store gets past the policy of that phone, because neither was tried on it. Desktop
Chrome does not show how Chrome on Android installs a page, nor whether it offers that in
the small browser window that opens from a link in Discord. Other phones with a policy
can differ. The microphone, the keyboard and Back in the APK are still untested.
