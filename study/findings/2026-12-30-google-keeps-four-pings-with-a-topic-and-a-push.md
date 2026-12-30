+++
id = "2026-12-30-google-keeps-four-pings-with-a-topic-and-a-push"
title = "Google keeps four pings with a Topic, and a push that shows nothing is shown anyway"
date = "2026-12-30"
status = "stands"
question = "Should the own app's pings carry a Topic, and may one be sent only to take another away?"
kind = "decision"
verdict = "No Topic and never a push only to clean up. Read in the documentation, not tried on a phone."
+++
The own app's bot sends a ping for what is new in the Inbox (`docs/design/app-server.md`,
"Pings"). Two short ways offered themselves: a `Topic` header (RFC 8030), so that a newer
ping about a session replaces the older one at the push service, and a push without a
notification to take away one that was answered elsewhere. Both were looked up on
2026-12-30, in the documentation only.

- **`Topic` counts at Google as a collapsible message, and those have a low limit.** Firebase
  (https://firebase.google.com/docs/cloud-messaging/customize-messages/collapsible-message-types)
  lists `Topic` among the ways to send one, and says: "The FCM server can simultaneously store
  four different collapsible messages per device, each with a different collapse key. If you
  exceed this number, FCM only keeps four collapse keys, with no determining factor on which
  keys are kept." With one topic per session, a phone that was off for a night would lose
  pings and nobody would know which. Without a topic the limit is 100, and past that all of
  them are dropped. So the bot sends no `Topic`, and the `tag` of the notification does the
  replacing on the phone.
- **A push that shows nothing is not silent.** Chrome then shows "This site has been updated in
  the background." by itself. The only exception web.dev gives is a page of the site that is
  open and focused (https://web.dev/articles/push-notifications-handling-messages and
  https://web.dev/articles/push-notifications-common-notification-patterns). So nothing is
  ever sent only to clean up: each real ping carries what still stands in the Inbox, and the
  worker takes the rest away then. The page does it too when it is opened.

What this does not establish: how a phone behaves. Neither was tried, not on the owner's
phone and not against Google, because no test in this repo contacts a push service. The page
of Firebase does not say in so many words that the value of `Topic` is the collapse key.
Mozilla, Apple and Microsoft were not looked up.
