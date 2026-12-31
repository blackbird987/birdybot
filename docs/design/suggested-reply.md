# The suggested reply: one line the owner can send, or change first

Many messages the owner types are a few words whose content the answer before them
already gave: "go", "yes, the blue one", "where are we". So an answer can carry the
message it expects:

    [BOT_CMD: /suggest]
    ~~~suggest
    Go, and leave the old button in
    ~~~

In the own app that line stands grey in the empty message field. A tap puts it in, with the
cursor at the end, and Send is a second tap. "Write your own" puts this one away.

It is not `/choices`. A choice answers a question with fixed answers, is sent with the tap
and stands under the answer in Discord too. A suggestion is one guess, to be read and
changed, and only the app has it.

Code: `bot/engine/directives/suggest.py` (read, offer, retire, how it was answered),
`repo_cmds.reads_like_repo_command`, `suggestions` in state.json, `app_inbox._send`,
`World._suggested` for the app, `app/src/components/suggestion.tsx`, and `draftFrom` and
`suggested` in `app/src/lib/outbox.ts`. Prompt: "A suggested reply" in `config.BOT_CONTEXT`.
Harness: `scripts/test_suggest.py`, `app/src/suggested.test.tsx`.

## Rules that must hold

- **Only the directive offers one.** Nothing is guessed from prose. It is looked for on the
  tilde-masked text, so one inside another session's brief offers nothing.
- **It never does anything by itself.** It is no Inbox item, no ping, no button in Discord,
  and the bot never sends it.
- **It shows in the field and nowhere else.** The directive and its block are out of the copy
  in Discord, the app's answer, a ping, a summary, the end card, what a parent reads of its
  child and the "resuming, last:" line.
- **Refused, never cut**: over 90 characters, more than one line, starting like a command,
  holding a directive or a key, or reading like a quick repo command (one shared function
  next to those patterns). Refused too next to `/chain` or `/spawn`, while a chain runs, and
  from the origins that may use no directive. The log says why.
- **Next to `/choices` the choices win.** Two offers under one answer is one too many.
- **Any later turn takes it away**, whoever started it: beside `close_offer` in
  `_execute_query`, in `lifecycle` for every other start, and in `app_inbox._send` right
  after the id of the send is stored, with no await in between. Only a run that is not a turn
  (`NOT_A_TURN`) and a check that found nothing new leave it. After a restart it stands only
  while its run is still the last turn, and never longer than a week.
- **The bot decides whether it was sent as it stood**, by comparing with what it stored (runs
  of spaces do not count), and only for a message from the app that is nothing but words.
  Then the source is `suggested_reply`: a person's message in every list there is, except
  that it never runs a quick repo command, because the words are the session's. Changed, it is
  an ordinary typed message.
- **A message made from one goes only while that one stands.** The app sends its id along.
  When something else happened since, the bot says `stale` and the app asks "Send it now?".
  After that it goes as the owner's own words. The app leaves the id out when the page on the
  screen already shows that the conversation went on.
- **Losing them is harmless.** An older version of the bot drops the key from state.json, and
  then there is just no suggestion.

A guest's session and a confined one may offer one, for the reason they may offer choices:
what the person sends is their own message with their own access.

The log has `suggested` when one was offered, and on the next message from the app how it was
answered (`as_it_was`, `changed` or `not`). That is what says whether they are worth it.
