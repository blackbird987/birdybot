+++
id = "2026-12-30-the-owner-s-phone-shows-a-ping-from-the-own-app"
title = "The owner's phone shows a ping from the own app"
date = "2026-12-30"
status = "stands"
question = "Does the owner's phone show a ping from the own app, although its policy refuses the APK?"
verdict = "Yes. With the page installed again from Chrome, the test ping showed (the owner, 2026-12-30)."
+++
What was asked: the phone's policy refuses the APK, so the own app is a page installed from
Chrome there. Google takes a ping for it
(`2026-12-30-google-takes-a-ping-without-a-contact-and-is-not`), but only the phone can say
whether it shows one, and the real pings (build 3 in `docs/design/leave-discord.md`) are
worth nothing when it does not.

What was done: the owner was asked to take the app off the phone, install it again in Chrome
from the https address, turn notifications on and tap "Send a test". They wrote that the
notification works and that they installed the app with that link. The bot, on v0.102.73, has
one ping in its log, taken by Google at 15:45:04, a few minutes before that message. The phone
was still paired afterwards, with no new code. So pings on that phone need no APK.

What this does not establish: it was one test, and only the owner saw it. Not whether a ping
comes on time while the phone sleeps or saves battery, and not whether Chrome made a real app
or only a shortcut. The phone's share menu tells that, and that answer is still open.
