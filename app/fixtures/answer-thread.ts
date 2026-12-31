import type { ThreadEvent } from "../contract";
import { recorder } from "./build";
import { ANSWER_THREAD } from "./families";
import answer from "./texts/answer.md?raw";

/** A short thread whose last answer holds a diff, a table, a list and headings. */
const r = recorder(ANSWER_THREAD, 47_900);
const brief = { actor: "system", source: "spawn" } as const;
const owner = { actor: "owner", source: "user_message" } as const;

r.add(120, "inbound", "Check the page numbers of the yearly booklet. The test print has none, and the contents page should point to the right ones.",
  { prompt: true }, brief);
r.add(120, "progress", "Thinking", { state: "started" }, { msg: 2301 });
r.add(112, "progress", "Done in 7m 40s", { state: "finished" }, { msg: 2301, run: "t-961" });
r.add(112, "result", "**The numbers are in the file, but not on the paper.** I can move them up. That makes the booklet two pages longer.", {
  status: "completed", origin: "direct", mode: "build", result_file: "t-961.md", shape: "inline",
  meta: { Cost: "$0.5210", Duration: "7m 40s" },
}, { msg: 2302, run: "t-961" });
r.add(61, "inbound", "Two more pages is fine. Move them.", {}, { ...owner, msg: 2303 });
r.add(61, "progress", "Building", { state: "started" }, { msg: 2304 });
for (const [minutes, text] of [
  [59, "Read the layout and the last test print"],
  [56, "Moved the page numbers up on 40 pages"],
  [54, "Built the contents page again"],
  [52, "Printed three pages to compare"],
  [49, "Review found nothing"],
] as const) {
  r.add(minutes, "message", text, { silent: true });
}
r.add(47, "progress", "Done in 13m 12s", { state: "finished" }, { msg: 2304, run: "t-962" });
r.add(47, "result", answer, {
  status: "completed", origin: "build", mode: "build", result_file: "t-962.md", shape: "inline",
  meta: { Cost: "$1.1040", Duration: "13m 12s", Branch: "work/t-962" },
}, { msg: 2306, run: "t-962" });
r.add(47, "suggested", "Go, and print 40 of them", { id: "sug-t-962" }, { run: "t-962" });

// It looks again by itself. Nothing new is no news, so all of this is one line.
for (const [minutes, run, text] of [
  [34, "q-963", "The test print is still in the queue."],
  [19, "q-964", "The test print is on page 12 of 42."],
] as const) {
  r.add(minutes, "inbound", "Look whether the test print is done.", { prompt: true }, { actor: "system", source: "wake" });
  r.add(minutes, "progress", "Thinking", { state: "started" }, { run });
  r.add(minutes, "progress", "Done in 9s", { state: "finished" }, { run });
  r.add(minutes, "nothing_new", "", { runs: [run] }, { run });
  r.add(minutes, "result", text, {
    status: "completed", origin: "direct", mode: "build", shape: "quiet", silent: true, meta: { Cost: "$0.0400", Duration: "9s" },
  }, { source: "wake", run });
}

export const answerEvents: ThreadEvent[] = r.events;
