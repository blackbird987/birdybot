+++
id = "2026-12-31-tailscale-on-the-owner-s-phone-goes-off-about"
title = "Tailscale on the owner's phone goes off about once a week"
date = "2026-12-31"
status = "open"
question = "Why does Tailscale keep going off on the owner's phone, and what keeps it on?"
verdict = "It went off three times from 5 to 31 December 2026, for between one and ten days. What stops it is open: a restart of the phone, an update of the app or closing it all fit. Android's Always-on VPN starts it again after the first two, not tried on that phone yet."
+++
The own app opens only over Tailscale: without it a notification arrives, but a tap leads nowhere. The owner wrote that Tailscale keeps going off on their phone, so "turn it on again" is not an answer.

The PC's Tailscale log goes back to 5 December. "now using" with the start of the phone's key means the phone answered, "does not know about peer" means it is not there ("adding connection to derp" is the PC's own). The phone was away for almost three days from 5 December, nine and a half days from 14 December, and one day from 30 December. From 26 to 30 December it was never away for over 22 minutes. Its login is valid until March 2027. The third time it was on the home network right before, opening the app was enough to bring it back, and the owner thinks they had closed it.

Read on 2026-12-31: Tailscale's Android app (main branch) has nothing that starts it after a restart of the phone or an update of the app. Android starts an always-on VPN app again after both (`VpnManagerService.java`), and leaves an app with a foreground service running when it is swiped away (`ActivityTaskSupervisor.java`). Only one VPN runs at a time (https://developer.android.com/develop/connectivity/vpn). In tailscale/tailscale#10013 a contributor confirms the restart, and one user reports a phone where it failed.

The owner was told to choose "Keep open" for it in the list of recent apps and to turn on Always-on VPN. The PC looks every minute until 2027-01-08 whether the phone is gone for an hour.

This does not establish what stopped it the first two times, nor that closing the app does it on that phone: nobody tried. The phone's administrator (`2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that`) may block the setting or bring a VPN of its own.
