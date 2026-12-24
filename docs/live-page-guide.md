# The Live page: a guide for the agent in the project

This is for you if you work in some project and its owner wants to see on their
phone what that project puts out. You need to know nothing about the bot this
guide comes from, apart from two commands of its script, in part 6.

In short: a project writes small JSON files into a folder `.live/` in its own
root, one file per section of the page. A valid file appears in the owner's app,
a deleted one disappears. There is nothing to register and nothing to configure.

## 1. What the page is for

The owner opens it on a phone, for a few seconds, and wants the outcome first:
what came out of this project. Token scans, trade statistics, who is on the
server, what the last run found.

- Two to five sections ("cards"), the most important one first.
- Results, and not how the job itself is doing. "Every five minutes, last run
  fine" is not a result. The page already says when a card is old.
- Not a log. One project writes about a thousand alerts a day: nobody reads
  those. Show how many there were, the best and the worst, and what is open now.
- Short words the owner uses, and no names from the code.
- One tap deeper is for the why: what a scan checked, how a trade went.

Find out what the project already knows before you design anything. Is it not
clear what the owner wants to see first? Ask once, with your own proposal in the
question. Then build it.

## 2. The format

One file is one card: `.live/<name>.json`, where the name is small letters,
digits and hyphens, at most 40.

```json
{
  "v": 1,
  "title": "Berths",
  "updated_at": 1798000000,
  "every": 300,
  "scope": "today",
  "order": 1,
  "blocks": [
    {"kind": "stats", "stats": [
      {"value": "14", "label": "ships in"},
      {"value": "3", "label": "berths free", "tone": "ok"}
    ]}
  ]
}
```

- `v`: always 1.
- `title`: at most 60 characters.
- `updated_at`: the moment the figures are from, in seconds since 1970 (UTC). Not
  milliseconds. More than five minutes in the future is an error.
- `every`: how many seconds there are between two writes. The card says it is old
  when it has missed about two of them. Use null for something that is made once
  and stays true. The key has to be there.
- `scope`, if you want: what the figures cover, such as "7 days".
- `order`, if you want: a number. Low comes first, cards without one come last.
- `blocks`: 1 to 12 of the blocks below, drawn from top to bottom.

All text is plain text on one line: no markdown, no HTML, and a line end becomes
a space. What is too long is cut. Every block may have a `title` of its own.
A `tone` is "ok", "problem" or "off", and is always drawn as an icon.

### stats: one to twelve figures

For the answer in one glance. A single one is drawn large; three fit in a row.
You write the value as the owner should read it, so round it and put the unit in.

```json
{"kind": "stats", "stats": [
  {"value": "+412 kg", "label": "since Monday", "tone": "ok"},
  {"value": "61%", "label": "of the trees done"}
]}
```

### chart: how something went over time

`form` is "bars" for amounts per day, which may be negative, or "line" for a
level such as a temperature. At most 400 points, oldest first; about 7 to 60 look
best. A `value` of null is a gap, which is not the same as 0. `prefix`, `suffix`
and `decimals` say how a value is written ("$", " kg", 2).

```json
{"kind": "chart", "form": "bars", "title": "Harvest against the plan", "suffix": " kg", "decimals": 0,
 "points": [
  {"label": "Mon", "value": 120},
  {"label": "Tue", "value": -45},
  {"label": "Wed", "value": null},
  {"label": "Thu", "value": 210}
 ],
 "caption": "Wednesday was rained off."}
```

### list: things with a name

For scans, trades, people, checks, and for events (give those an `at`). `id` and
`title` are needed, the rest is optional: a `tag` beside the title, a `text`
under it, a `value` on the right, a time in `at`, a `tone`.

The first few rows are shown and the others are behind a button, so put the ones
that matter first. At most 200 rows. Is there more? Send the ones that matter
and give the real number in `total`. `empty` is the line for when there is
nothing, which is a result too.

```json
{"kind": "list", "total": 48, "empty": "No ship was turned away today",
 "rows": [
  {"id": "2217", "title": "Sea Lark", "tag": "12 m", "text": "Too deep for berth 4", "value": "turned away",
   "at": 1797998200, "tone": "problem",
   "detail": [
    {"kind": "status", "word": "Turned away", "tone": "problem", "text": "Berth 4 is 1.8 m deep"},
    {"kind": "list", "title": "What was checked", "rows": [
      {"id": "length", "title": "Length", "value": "12 of 15 m", "tone": "ok"},
      {"id": "depth", "title": "Depth", "value": "2.1 of 1.8 m", "tone": "problem"},
      {"id": "crane", "title": "Crane", "value": "not needed", "tone": "off"}
    ]}
   ]},
  {"id": "2216", "title": "Morning Gull", "tag": "8 m", "text": "Berth 2", "at": 1797991000, "tone": "ok"}
 ]}
```

`detail` is a page of its own behind the row: a list of the same blocks. It goes
one level deep, so a list inside a detail has no `detail`. Use an `id` once in a
card, and keep it the same between two writes: an open page is found again by it.
That page starts with the `value` and `text` of the row. When its first block
says the same, or more ("Bought", then "Bought for $20"), they are left out.

### status: how something is right now

One word or two, with a `tone`. `at` is since when.

```json
{"kind": "status", "word": "Open", "tone": "ok", "text": "Both gates", "at": 1797966000}
```

### text: one short paragraph

For what a figure can't say. If you need three of them, it is a report and not a
Live page.

```json
{"kind": "text", "text": "The north quay is closed until the crane is back."}
```

### link: the place with everything

Only http and https. It opens outside the app.

```json
{"kind": "link", "label": "The tide table", "url": "https://tides.example/harbor"}
```

## 3. Where to write from

From the job or service that already has the figures, right after it has them.
Then the card is as new as the figures, and there is no second program to keep
alive. Never add a slow query for the page, and never let the page start work:
nothing on it reaches back into the project.

## 4. How to write

- To a temporary file in the same folder, then rename it over the old one. Then
  nobody ever reads half a file.
- The folder is in the root of the project the running program belongs to. Work
  it out from the program's own place and not from the current folder. A build's
  own copy of the project then writes in its own `.live/`, so nothing of a test
  shows up on the page.
- `.live` is a real folder and each file in it a real file. A link is not followed.
- A failure to write goes to the job's own log and never breaks or slows the job.
- No figures yet, or none this time? Write that ("Nothing yet"), and do not leave
  old ones there as if they were new.
- `updated_at` is when the figures are from, which is not always now.

Python:

```python
import json, logging, os, time
from pathlib import Path

LIVE = Path(__file__).resolve().parents[1] / ".live"  # the project's own root

def write_card(name, card):
    """A section of the owner's Live page. Never the reason the job fails."""
    try:
        LIVE.mkdir(exist_ok=True)
        temporary = LIVE / f".{name}.{os.getpid()}.tmp"
        temporary.write_text(json.dumps(card, allow_nan=False), encoding="utf-8")
        os.replace(temporary, LIVE / f"{name}.json")
    except Exception:
        logging.getLogger(__name__).warning("Live page: could not write %s", name, exc_info=True)

write_card("berths", {
    "v": 1, "title": "Berths", "updated_at": time.time(), "every": 300,
    "blocks": [{"kind": "stats", "stats": [{"value": "14", "label": "ships in"}]}],
})
```

C#, where `root` is the project's root and not the folder the program was built in:

```csharp
void WriteCard(string root, string name, object card)
{
    try
    {
        var folder = Directory.CreateDirectory(Path.Combine(root, ".live")).FullName;
        var temporary = Path.Combine(folder, $".{name}.{Environment.ProcessId}.tmp");
        File.WriteAllText(temporary, JsonSerializer.Serialize(card));
        File.Move(temporary, Path.Combine(folder, $"{name}.json"), overwrite: true);
    }
    catch (Exception e) { logger.LogWarning(e, "Live page: could not write {Name}", name); }
}
```

Shell:

```sh
live="$root/.live"; mkdir -p "$live"
jq -n --arg size "$size" --argjson now "$(date +%s)" '{v: 1, title: "Backup", updated_at: $now, every: 86400,
  blocks: [{kind: "stats", stats: [{value: $size, label: "saved last night"}]}]}' > "$live/.backup.$$.tmp" \
  && mv "$live/.backup.$$.tmp" "$live/backup.json" || echo "Live page: could not write backup" >&2
```

## 5. What never goes in

Keys, tokens, passwords, private messages, and other people's private data: no
addresses, no locations, no chat texts. A name somebody chose for a public game
is fine. The owner's app hides what looks like a key, but that filter does not
know what is private. That is up to you.

It also hides things that only look like a key:

- A hash of 64 hex characters, such as a transaction id. It has the shape of a
  private key. Leave it out, write it as `tx 0x...`, or give a `link` to the page
  of an explorer. As the `id` of a row it is refused: use the first 16 characters.
- A name behind a word like "token:" in one text. Put the name alone in `title`.

## 6. Hooking it up

One change in the project, through its normal build, review and merge:

1. The writer, called from the job that has the figures.
2. `.live/` in the project's `.gitignore`.
3. A test for the writer: what it makes of normal figures, of no figures, and that
   a folder it can't write to does not break the job.
4. A short section "Live page" in the project's own CLAUDE.md or README: which
   code writes which card, and the command that checks them.
5. A line in the changelog, if the project has one.

Then whatever runs has to pick up the new code: restart the service, or wait for
the next run of the job. Until then there is nothing to see. Restart something
only if you may; otherwise say that it is needed.

While you work, look at what you have:

    python3 {script} check
    python3 {script} show

`check` names every problem with its place, by the same rules as the app. Only a
mistake outside the blocks (in `updated_at`, say) hides the rest of that file, so
run it again after you fix one. `show` prints the page as text. Both read `.live/`
in the project you are in, or the folder you name.

## 7. When it is done

When `check` finds no problem in files that the real job wrote, in the project's
main checkout, after the merge. Files you made by hand prove nothing.

Say in your last message which cards are live, and which ones still wait for
their job to run, and when that is.

## 8. What it can't do

- A project on the owner's other machine is not covered. Its files are not read.
- The page does not send anything, such as a notification.
- There are no buttons on it. The owner can ask about a row, and that starts a
  session in the project.
- At most 12 cards, 256 KB in one file, 12 blocks in a card, 200 rows in a list.
