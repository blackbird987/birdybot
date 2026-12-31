+++
id = "2026-12-31-tailscale-on-the-owner-s-phone-goes-off-about"
title = "Tailscale on the owner's phone goes off about once a week"
date = "2026-12-31"
status = "open"
question = "Why does Tailscale keep going off on the owner's phone, and what keeps it on?"
verdict = "It went off three times from 5 to 31 December 2026 and stayed off for days. Most likely nothing starts it again after a restart of the phone or an update of the app. Android's Always-on VPN does both, not tried on that phone yet."
+++
The own app opens only over Tailscale. A notification arrives without it, but a tap on one then leads nowhere. The owner wrote that Tailscale keeps going off on their phone and that it is annoying, so "turn it on again" is not an answer.

What the PC saw: its Tailscale log goes back to 5 December. In it "now using" with the start of the phone's key means the phone answered, and "does not know about peer" means the relay says the phone is not there. "adding connection to derp" is the PC's own and says nothing about the phone. The phone was away for almost three days from 5 December, for nine and a half days from 14 December, and again since 30 December. In between it stayed on for six to seven days, with no gap over three hours. Its login is valid until March 2027, so it is not an expired login. The third time it was on the home network right before, so that time it was not a change of network either.

What the sources say, all read on 2026-12-31: the manifest of Tailscale's Android app (main branch) has nothing that starts it after a restart of the phone or after an update of the app. Android's own code (`VpnManagerService.java`) starts an always-on VPN app again after its update and at the first unlock after a restart. Android's page on VPNs (https://developer.android.com/develop/connectivity/vpn) describes always-on for Android 7.0 and later, and says that only one VPN runs per user or profile: a new one stops the one that was on. In tailscale/tailscale#10013 a contributor confirms that always-on brings it back after a restart, and one user reports a phone where it did not. tailscale/tailscale#15736 is about phones that drop it after an hour or two, which is not the pattern here.

The owner was told the same day to turn on Always-on VPN for Tailscale and to put it on the phone's list of apps that are never put to sleep. Whether that holds is looked at on 2027-01-08, with the same log.

What this does not establish: what switched it off those three times. Nobody looked at the phone, and another VPN app, the phone's battery saving or the owner's own hand fit the log as well. The phone has an administrator's policy (`2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that`), which may block the setting or bring a VPN of its own.
