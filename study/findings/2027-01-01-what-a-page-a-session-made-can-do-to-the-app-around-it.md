+++
id = "2027-01-01-what-a-page-a-session-made-can-do-to-the-app-around-it"
title = "What a page a session made can do to the app around it: fill its history, and never stop"
date = "2027-01-01"
status = "stands"
question = "Can a page inside the app keep the owner from getting out?"
verdict = "Not by filling the history: Close always works, and Escape while the app has the keyboard. A page that never stops holds up nothing where the browser gives the frame a process of its own, and freezes the app where it doesn't."
+++
`scripts/page_open_check.py` opens and closes pages in the built app in real browsers.

**History.** Close, and Escape with the focus on the app's own button, end at the same session,
and the next Back is home. Also after a page added 70 entries (the browser keeps 50, so the app's own was gone) or called `history.go`.
The browser's Back goes through the page's own steps first: 2 times after one tapped link, 11
after 10 entries, and the page was still open after 80 when it had added 70. The same in Chrome
159 and Electron 45 (Chromium 156). In Chromium 143 and Firefox 162 a page has no scripts, so
only the quiet page and the one with links were tried there, and those were right.

**Never stopping**, with a loop before or after loading, at 360 and 1280 px. Chrome 159 and
Electron run the frame in a process of its own: the app answered and closed the page within
3 ms. **With Chrome's site isolation off, the app froze with it**, tried with the loop after
loading at 360 px. That a page is open is in the app's memory only, so a new start comes without it.

What this does not establish: whether a phone gives the page a process of its own. No real
phone was used, nor Android's WebView or Safari. Headless Chrome at a phone's size, on a
computer, was the nearest thing.
