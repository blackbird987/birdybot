+++
id = "2026-12-31-tailscale-on-the-owner-s-phone-goes-off-about"
title = "Tailscale on the owner's phone goes off about once a week"
date = "2026-12-31"
status = "open"
question = "Why does Tailscale keep going off on the owner's phone, and what keeps it on?"
verdict = "It went off three times from 5 to 31 December 2026 and stayed off for days. Most likely nothing starts it again after a restart of the phone or an update of the app. Android's Always-on VPN does both, not tried on that phone yet."
+++
The own app opens only over Tailscale: without it a notification arrives, but a tap leads nowhere. The owner wrote that Tailscale keeps going off on their phone, so "turn it on again" is not an answer.

The PC's Tailscale log goes back to 5 December. "now using" with the start of the phone's key means the phone answered, "does not know about peer" means it is not there ("adding connection to derp" is the PC's own). The phone was away for almost three days from 5 December, nine and a half days from 14 December, and again since 30 December. In between it stayed on for six to seven days, with no gap over three hours. Its login is valid until March 2027, and the third time it was on the home network right before.

Read on 2026-12-31: the manifest of Tailscale's Android app (main branch) has nothing that starts it after a restart of the phone or an update of the app. Android's own code (`VpnManagerService.java`) starts an always-on VPN app again after both. Only one VPN runs at a time (https://developer.android.com/develop/connectivity/vpn). In tailscale/tailscale#10013 a contributor confirms the restart, and one user reports a phone where it failed. The loss after an hour or two in tailscale/tailscale#15736 is not the pattern here.

The owner was told the same day to turn on Always-on VPN and to keep Tailscale off the phone's sleep list. The same log is read again on 2027-01-08.

This does not establish what switched it off: nobody looked at the phone, and another VPN app, battery saving or the owner's own hand fit the log as well. The phone's administrator (`2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that`) may block the setting or bring a VPN of its own.
