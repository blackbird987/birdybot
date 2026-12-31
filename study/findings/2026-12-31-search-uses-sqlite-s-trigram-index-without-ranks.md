+++
id = "2026-12-31-search-uses-sqlite-s-trigram-index-without-ranks"
title = "Search uses SQLite's trigram index without ranks, and every find is read again"
date = "2026-12-31"
status = "stands"
question = "Which index can find half words without accents in 57 million characters of the bot's conversations, and what does it cost?"
verdict = "One contentless FTS5 table with trigrams and detail=none, whose row number is the time of the message. On invented data of the real size: about 91 s to build in the background, 115 MB, 46 MB of extra memory, and most questions under 200 ms."
+++
Measured on invented data of the real size: 159,000 old messages in 3,961 threads (89,000
with text, 57 million characters) and a log of 27,000 events.

**Why this one.** Half words rule out an index of whole words, so it is runs of three
characters. `detail=none` leaves out where they stood, which makes every answer a "maybe".
That costs little: every find is read again anyway, because the log only grows and still
holds words that were edited away. The row number is the time, so newest first over both
stores is the order of the index itself. An index by rank would be 47 MB
instead of 82, and harder to page.

**The index alone**: 82 MB, 11 s of writing, the newest 60 candidates within 2.1 ms.

**The finished whole**, on a busy machine while a session was being written:

- First build 91 s, 46 MB of extra memory, 115 MB on disk. The server's loop was held up
  35 ms at most, a page took 58 at most.
- A question, median in ms: rare word 17, nothing found 16, "de" alone 1 (names only), "the"
  44 to 50, common word 83, less common 178, half a word 155, four words 122, own words 69.
  Over the wish of 200: a very seldom word 247, a seldom word in one project 206.

**What made the difference.** The first version took 500 to 700 ms for a seldom word. The
filter for keys was slow, not the index. Now the words are looked for first, and only what
holds them is filtered.

What this does not establish: the figures on the real stores, whose words are spread
differently, and whether newest first is right for a word said often.
`scripts/search_check.py` measures the real ones.
