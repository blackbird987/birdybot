import type { ThreadResponse } from "../contract";
import { choices, fakeId, fileKinds, minutesAgo, NO_ACTIONS, recorder } from "./build";
import { BOOKLET, branched } from "./families";
import { sketches } from "./pictures";
import { settings } from "./settings";
import build from "./texts/build.md?raw";
import diagnosis from "./texts/diagnosis.md?raw";
import long from "./texts/long.md?raw";
import verifyOk from "./texts/verify-ok.md?raw";

/** The thread every link leads to: one job from question to end card and on. */
export const MAIN_THREAD = fakeId(100);

const r = recorder(MAIN_THREAD, 48_200);
const owner = { actor: "owner", source: "user_message" } as const;

r.add(312, "history_loaded", "", { session_id: "sample-session-1", count: 6 });

// A question, an answer that asks back, and the tap that picks.
r.add(310, "inbound", "The tide chart for Westkade reads an hour late since the clocks changed. Can you look why? Screenshot attached.",
  { attachments: ["westkade-chart.png"], pictures: sketches("phone") }, { ...owner, msg: 1001 });
r.add(310, "progress", "Thinking", { state: "started" }, { msg: 1002 });
r.add(307, "progress", "Done in 2m 51s", { state: "finished" }, { msg: 1002, run: "q-901" });
r.add(307, "result", diagnosis, {
  status: "completed", origin: "direct", mode: "explore", result_file: "q-901.md", shape: "inline",
  meta: { Cost: "$0.4120", Duration: "2m 51s", Tokens: "9.8k", Turns: "14", Mode: "explore" },
  buttons: [choices("q-901", "Per chart", "At midnight"), [{ label: "Mode", data: "mode:q-901" }]],
}, { msg: 1003, run: "q-901" });
r.add(296, "tap", "", { callback: "choice:q-901:0", label: "Per chart" }, { actor: "owner", msg: 1003 });
r.add(296, "buttons_removed", "", { prefix: "choice:" }, { msg: 1003 });

// The build goes quiet once and comes back.
r.add(295, "message", "Build started, then review and verify. It merges itself when all three pass.", { silent: true }, { msg: 1004 });
r.add(295, "progress", "Building", { state: "started" }, { msg: 1005 });
r.add(283, "progress", "No output for 8 minutes", { state: "stalled" }, { msg: 1005, run: "t-902" });
r.add(281, "progress", "", { state: "recovered" }, { msg: 1005, run: "t-902" });
r.add(268, "progress", "Done in 26m 40s", { state: "finished" }, { msg: 1005, run: "t-902" });
r.add(268, "result", build, {
  status: "completed", origin: "build", mode: "build", result_file: "t-902.md", shape: "summary",
  meta: { Cost: "$3.1870", Duration: "26m 40s", Tokens: "61.2k", Turns: "58", Mode: "build", Branch: "work/t-902" },
  message_ids: [fakeId(1006), fakeId(1007)],
  buttons: [[{ label: "Diff", data: "diff:t-902" }]],
}, { msg: 1006, run: "t-902" });
r.add(267, "message", "Review running", { silent: true }, { msg: 1008 });
r.add(259, "edit", "**Review:** 1 remark, fixed. The noon lookup now has a comment that says why it is noon.", { buttons: [] }, { msg: 1008 });

// Verify fails, for a reason of its own.
r.add(258, "progress", "Verifying", { state: "started" }, { msg: 1009 });
r.add(251, "progress", "Failed after 6m 12s", { state: "failed" }, { msg: 1009, run: "t-903" });
r.add(251, "result", "The check could not finish. The test site came up, but the first chart stayed empty.", {
  status: "failed", origin: "verify", mode: "build", result_file: "t-903.md", shape: "inline",
  error_text: "TimeoutError: no station answered within 60 s\n  at waitForStation (check/site.ts:41)\n  stations in database: 0 of 6",
  meta: { Cost: "$0.6400", Duration: "6m 12s", Turns: "11", Mode: "build", Branch: "work/t-902" },
  buttons: [[{ label: "Retry", data: "retry:t-903" }]],
}, { msg: 1010, run: "t-903" });
r.add(250, "message", "Waiting 5 minutes before the next try.", { silent: true }, { msg: 1011 });
r.add(245, "delete", "", {}, { msg: 1011 });
r.add(244, "tap", "", { callback: "retry:t-903", label: "Retry" }, { actor: "owner", msg: 1010 });
r.add(244, "progress", "Verifying", { state: "started" }, { msg: 1012 });
r.add(235, "progress", "Done in 8m 55s", { state: "finished" }, { msg: 1012, run: "t-904" });
// Several at once, just before the answer they are about.
r.add(235, "file", "The other four stations, on the same day", {
  files: ["noordhaven", "oosterwad", "zandplaat", "all-stations"].map((name, n) => ({ name: `${name}.png`, size: 90_000 + 7_000 * n })),
  pictures: sketches("north", "east", "small", "wide"),
}, { msg: 1024 });
r.add(235, "result", verifyOk, {
  status: "completed", origin: "verify", mode: "build", result_file: "t-904.md", shape: "inline",
  meta: { Cost: "$0.8815", Duration: "8m 55s", Turns: "19", Mode: "build", Branch: "work/t-902" },
}, { msg: 1013, run: "t-904" });
r.add(234, "file", "The day of the clock change, before and after", {
  files: [{ name: "clock-change-before-after.png", size: 184_320 }, { name: "westkade-2026.csv", size: 61_944, open: "text" },
    { name: "sluice-report.docx", size: 30_208, open: "save" }, { name: "from-before.log" }],
  pictures: sketches("wide", null),
}, { msg: 1014 });

// The merge waits for a word from the owner.
r.add(233, "message", "**Merge held.** You asked to see it first. The branch is ready: 4 files changed, 96 lines added, 31 removed.", {
  mention: true,
  buttons: [[{ label: "Merge", data: "merge:t-902" }, { label: "Discard", data: "discard:t-902" }]],
}, { msg: 1015 });

r.add(180, "gap", "", { dropped: 3 }, { source: "event_log" });

// A Dutch voice note, and a long answer to it.
r.add(171, "inbound", "Ziet er goed uit, je mag hem samenvoegen. En kun je daarna uitzoeken of een windcorrectie de voorspelling beter maakt? Vergelijk het met de gemeten standen van dit jaar, en zeg ook gerust als het niks oplevert.",
  { voice: true }, { ...owner, msg: 1016 });
r.add(170, "edit", "**Merged.** 4 files changed, 96 lines added, 31 removed.", { buttons: [] }, { msg: 1015 });
r.add(170, "progress", "Thinking", { state: "started" }, { msg: 1017 });
r.add(131, "progress", "Done in 38m 20s", { state: "finished" }, { msg: 1017, run: "q-905" });
r.add(131, "result", long, {
  status: "completed", origin: "direct", mode: "explore", result_file: "q-905.md", shape: "summary",
  meta: { Cost: "$5.0230", Duration: "38m 20s", Tokens: "88.0k", Turns: "73", Mode: "explore" },
  message_ids: [fakeId(1018), fakeId(1019), fakeId(1020)],
}, { msg: 1018, run: "q-905" });
r.add(131, "suggested", "Go, and write the correction in the report", { id: "sug-q-905" }, { run: "q-905" });

r.add(64, "card", "Charts read the right hour again, on every day of the year.", {
  title: "Tide chart an hour off",
  fields: [
    ["You asked", "Why the Westkade chart reads an hour late since the clock change, and whether a wind correction helps."],
    ["Before", "- Every chart since 25 October was labelled one hour late"],
    ["Now", "- Charts use the offset of the day they show\n- All six stations checked against the published table"],
    ["Decided", "- Fixed per chart instead of once a night, because old charts were wrong too"],
    ["For you", "- Was the sensor at Zandplaat serviced around 9 June?"],
    ["Next", "1. **Wind term:** add it for the three northern stations"],
  ],
  color: "gold", footer: "3 answers, $10.14, merged", image: "clock-change-before-after.png",
  pictures: sketches("wide"),
}, { msg: 1021 });

// And on it goes: this run is still going.
r.add(12, "inbound", "Yes, the sensor was replaced on 9 June, so your split is right. Go ahead with the wind term for the three northern stations.",
  {}, { ...owner, msg: 1022 });
r.add(12, "progress", "Building", { state: "started" }, { msg: 1023 });

const last = r.events.at(-1)!;

export const mainThread: ThreadResponse = {
  thread: {
    id: MAIN_THREAD,
    title: "Tide chart reads an hour late",
    repo: "tide-tables",
    state: "running",
    last_line: "Go ahead with the wind term for the three northern stations.",
    last_activity_at: minutesAgo(1),
    pinned: false,
    pinned_at: null,
    target: "q-317",
    parent: branched(BOOKLET),
  },
  events: r.events,
  next_after: last.id,
  has_more: false,
  has_earlier: false,
  latest_id: last.id + 37,
  log_started_at: null,
  resting: null,
  live: {
    instance_id: "t-906",
    thread_id: MAIN_THREAD,
    repo: "tide-tables",
    title: "Tide chart reads an hour late",
    headline: "Adding the wind term for the northern stations",
    activity: "Editing tides/wind.py",
    started_at: minutesAgo(12),
    context_pct: 41,
    state: "running",
  },
  actions: { ...NO_ACTIONS, stop: "t-906" },
  item: null,
  family: null,
  waiting: [{
    id: "5b1c", revision: 0, since: minutesAgo(4), text: "Leave the wind term out for the harbors behind the dyke.", button: null,
    attachments: [{ name: "dyke-map.pdf", size: 212_400, kind: "file" }], by: null, client_id: null,
    state: "waiting", can: ["send_now", "change", "cancel_waiting"],
  }, {
    id: "5b1d", revision: 0, since: minutesAgo(2), text: "And run the comparison over last winter too.", button: null,
    attachments: [], by: null, client_id: null, state: "waiting", can: ["send_now", "change", "cancel_waiting"],
  }],
  interrupt: { allowed: true, why: null, lost: ["Build & ship ends at build and does not go on by itself."] },
  live_page: true,
  voice: true,
  files: fileKinds,
  settings: settings({ mode: "build" }),
};
