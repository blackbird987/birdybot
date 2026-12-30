+++
id = "2026-12-30-google-takes-a-ping-without-a-contact-and-is-not"
title = "Google takes a ping without a contact, and is not ready in the first second"
date = "2026-12-30"
status = "stands"
question = "What does Google's push service do with the pings the own app's server sends?"
verdict = "It takes them without a contact (sub). In the first second after subscribing it can say 410 or lose one, and three seconds later all arrived."
+++
The own app's server sends Web Push (`docs/design/app-server.md`, "Pings"). The session
that wrote the brief for that build measured this against the real service of Google on
2026-12-30, between 00:44 and 00:48, with about 26 requests. It used Chrome 159.0.8154.112
and Chrome for Testing 159.0.8154.6, without a window, in new profiles. The request was the
one the build sends, signed without `sub`. The session that built it did not measure again,
because no test in this repo contacts Google.

- **No contact is needed.** Without `sub`, which RFC 8292 leaves optional, Google said 201
  and the browser showed the ping 0.6 seconds later.
- **An address is not ready at once.** Pings sent 0.3 to 0.8 seconds after subscribing got a
  410 although the address was fine, or a 201 and never arrived. After 3 seconds all arrived.
  So the bot waits until an address is 5 seconds old, and does not believe a 410 or 404 in
  its first minute (`SETTLE_SECS` and `NEW_SECS` in `bot/app_server/access.py`).
- **Subscribing can be slow.** In a new profile `subscribe()` took 25 seconds or more at
  times, so the page sets no time limit on it and says that it is busy.
- **"Taken" does not mean that anybody listens.** 0.3 seconds after unsubscribing Google still
  said 201, and 410 at 9 seconds.

What this does not establish: anything about the owner's phone. Chrome on Android
registers through Google Play services and not by itself, so its times can differ, and
only the phone can say whether it shows a ping. Nor whether Apple, Mozilla or Microsoft take
one without a contact. The counts are small, and how long an address needs was not measured
between 0.8 and 3 seconds.
