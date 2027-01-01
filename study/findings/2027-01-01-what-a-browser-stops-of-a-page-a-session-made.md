+++
id = "2027-01-01-what-a-browser-stops-of-a-page-a-session-made"
title = "What a browser stops of a page a session made, and what only the allowlist header stops"
date = "2027-01-01"
status = "stands"
question = "Can a page that a session made be shown in the app without it reaching the login, the app's storage or the network?"
verdict = "Yes, with scripts only in Chromium 152 or newer. A content policy and a sandbox stop everything but WebRTC and name lookups. The header Connection-Allowlist: () stops those, and only newer Chromium has it."
+++
A session hands over one HTML file and the app shows it in a frame. `scripts/test_page_walls.py`
shows real browsers a page with 148 tries to get out: as built, and with every wall taken
away once, to see that it then does get out.

**As built, nothing got out**: Chrome 159.0.8154, Chromium 156.0.8078 (the desktop app's
Electron 45.8.2), Chromium 143.0.7499 and Firefox 162, framed, in a tab and in somebody else's page.

**What stopped what:**

- Sandbox without an origin: storage, cookies, the app around it, windows, forms.
- Content policy `default-src 'none'`: every fetch, picture, style, font, worker and frame.
- The app's own `frame-src`: going elsewhere inside the frame.
- **Neither stops WebRTC, name lookups, `<link rel=preconnect>` or, in a tab, early loading.**
  `Connection-Allowlist: ()` does, the empty list too. Chromium 143 and Firefox ignore it.
- **Without scripts a name lookup and a preconnect still got out of plain markup** in those
  two, also from a frame in `srcdoc`. So there the server takes `<link>` and `<iframe>` out.

**Chromium 156 with the header ends the process of a page that makes a WebRTC call from a
`srcdoc` frame.** The app around it goes on. 159 doesn't.

What a page can still do: send the app a message nobody listens to, and fill the history of
the tab with its own steps. The app handles both.

What this does not establish: anything about a real phone, Android's WebView or Safari,
or about ways out that nobody thought of. A try that never got out with every wall gone has
its reason in `NEVER` in the script, and proves nothing.
