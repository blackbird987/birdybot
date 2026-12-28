import { describe, expect, it } from "vitest";
import { choices, fakeId, recorder } from "../../fixtures/build";
import { fixtureData } from "../../fixtures/client";
import { MAIN_THREAD, threads } from "../../fixtures/home";
import type { ThreadResponse } from "../../contract";
import { mergeNewest } from "./data";
import { readDiff } from "./diff";
import { foldThread, groupTurns, settleRuns, type Turn } from "./fold";
import { type Pages, visit } from "./pages";
import { loneNote, splitQuestion, turnBlocks, turnState, turnTitle } from "./turns";

/** How a thread is drawn: diffs, turns, and what stays in memory. */

describe("diffs", () => {
  it("colours only a block that says it is one", () => {
    const list = "parts:\n  - tables\n- moon\n+ harbour";
    expect(readDiff("yaml", list)).toBeNull();
    expect(readDiff(null, list)).toBeNull();
    expect(readDiff("diff", list)).toMatchObject({ added: 1, removed: 1, file: null });
  });
  it("tells the names of the files from the lines", () => {
    const text = [
      "diff --git a/x.sql b/x.sql", "index 1..2 100644", "--- a/x.sql", "+++ b/x.sql", "@@ -1,3 +1,3 @@",
      " select", "--- an old comment", "+-- a new one", "\\ No newline at end of file",
    ].join("\n");
    const diff = readDiff("diff", text)!;
    expect(diff.lines.map((l) => l.kind)).toEqual(["head", "head", "head", "head", "head", "same", "del", "add", "head"]);
    expect(diff).toMatchObject({ added: 1, removed: 1, file: "x.sql" });
    expect(diff.lines.map((l) => l.text).join("\n")).toBe(text);
  });
  it("names a file that is gone by what it was called", () => {
    expect(readDiff("patch", "--- a/x\n+++ /dev/null\n-a")).toMatchObject({ file: "x", removed: 1 });
    expect(readDiff("patch", "--- /dev/null\n+++ b/x\n+a")).toMatchObject({ file: "x", added: 1 });
  });
});

const turnsOf = (write: (r: ReturnType<typeof recorder>) => void): Turn[] => {
  const r = recorder("1", 1);
  write(r);
  return groupTurns(foldThread(r.events));
};
const you = { actor: "owner", source: "user_message" } as const;

describe("turns", () => {
  const [turn] = turnsOf((r) => {
    r.add(20, "inbound", "Move **them**\nplease", {}, { ...you, msg: 1 });
    r.add(19, "progress", "Building", { state: "started" }, { msg: 2 });
    r.add(15, "message", "Review running", { silent: true }, { msg: 3 });
    r.add(10, "progress", "", { state: "finished" }, { msg: 2, run: "q-1" });
    r.add(10, "result", "Moved.", { status: "completed" }, { msg: 4, run: "q-1" });
  });
  it("puts what happened during a run in one panel, and the answer after it", () => {
    const blocks = turnBlocks(turn!.items);
    expect(blocks.map((b) => (b.type === "steps" ? "steps" : b.item.type))).toEqual(["steps", "answer"]);
    expect(blocks[0]).toMatchObject({ took: 9 * 60, steps: [{ type: "note" }] });
  });
  it("keeps pictures out of it: with the answer they were made for, or after a run without one", () => {
    const [answered, killed, running] = turnsOf((r) => {
      const picture = (ago: number, msg: number) =>
        r.add(ago, "file", "", { files: [{ name: "a.png", size: 9 }], pictures: [{ at: 0, width: 8, height: 6 }] }, { msg });
      r.add(20, "inbound", "Draw it", {}, { ...you, msg: 1 });
      r.add(19, "progress", "Drawing", { state: "started" }, { msg: 2 });
      r.add(18, "file", "", { files: [{ name: "a.csv", size: 9 }] }, { msg: 3 });
      picture(17, 4);
      r.add(16, "progress", "", { state: "finished" }, { msg: 2, run: "q-1" });
      picture(16, 5);
      r.add(16, "result", "Drawn.", { status: "completed" }, { msg: 6, run: "q-1" });
      r.add(9, "inbound", "Again", {}, { ...you, msg: 7 });
      r.add(8, "progress", "Drawing", { state: "started" }, { msg: 8 });
      picture(7, 9);
      r.add(6, "progress", "", { state: "killed" }, { msg: 8, run: "q-2" });
      r.add(5, "inbound", "Look", {}, { ...you, msg: 10 });
      picture(4, 11);
    });
    const shape = (turn: typeof answered) =>
      turnBlocks(turn!.items).map((b) => (b.type === "steps" ? `steps ${b.steps.length}` : `${b.item.type} ${b.pictures.length}`));
    expect(shape(answered)).toEqual(["steps 1", "answer 2"]);
    expect(shape(killed)).toEqual(["steps 0", "files 0"]);
    expect(shape(running)).toEqual(["files 0"]);
  });
  it("is called after what was asked", () => {
    expect(turnTitle(turn!)).toBe("Move them");
    expect(turnState(turn!)).toBe("finished");
  });
  it("shows what a session was started about, instead of folding one line up", () => {
    const [about, asked] = turnsOf((r) => {
      r.add(9, "message", "-# About: Live, Stations, Anchor Bay", { silent: true }, { msg: 1 });
      r.add(9, "inbound", "Why is this one late?", {}, { ...you, msg: 2 });
      r.add(8, "message", "Review running", { silent: true }, { msg: 3 });
    });
    expect(loneNote(about!)).not.toBeNull();
    expect(turnTitle(about!)).toBe("About: Live, Stations, Anchor Bay");
    expect(loneNote(asked!)).toBeNull();
  });
  it("stands as its last run does", () => {
    const [failed, silent, asks] = turnsOf((r) => {
      r.add(9, "inbound", "a", {}, { ...you, msg: 1 });
      r.add(8, "result", "No.", { status: "failed" }, { msg: 2, run: "q-1" });
      r.add(7, "inbound", "b", {}, { ...you, msg: 3 });
      r.add(6, "inbound", "c", {}, { ...you, msg: 4 });
      r.add(5, "result", "Which?", { status: "completed", buttons: [choices("q-2", "A", "B")] }, { msg: 5, run: "q-2" });
    });
    expect([failed, silent, asks].map((t) => turnState(t!))).toEqual(["failed", "unanswered", "waiting"]);
  });
  it("ends a run that has no end in the log, unless it is the one that is live", () => {
    const r = recorder("1", 1);
    r.add(9, "inbound", "a", {}, { ...you, msg: 1 });
    r.add(8, "progress", "Thinking", { state: "started" }, { msg: 2 });
    r.add(7, "inbound", "b", {}, { ...you, msg: 3 });
    r.add(6, "progress", "Thinking", { state: "started" }, { msg: 4 });
    r.add(5, "progress", "", { state: "recovered" }, { msg: 4, run: "q-1" });
    r.add(4, "result", "Done.", { status: "completed" }, { msg: 5, run: "q-1" });
    r.add(3, "progress", "Thinking", { state: "started" }, { msg: 6 });
    const items = foldThread(r.events);
    const states = (live: { instance_id: string } | null) =>
      settleRuns(items, live).flatMap((item) => (item.type === "run" ? [item.state] : []));
    expect(states(null)).toEqual(["interrupted", "finished", "interrupted"]);
    expect(states({ instance_id: "q-2" })).toEqual(["interrupted", "finished", "started"]);
    expect(settleRuns(items, null).map((item) => item.key)).toEqual(items.map((item) => item.key));
    // A start that waits behind it is not this run.
    const known = foldThread(r.events.slice(0, 5));
    expect(settleRuns(known, { instance_id: "q-9" }).at(-1)).toMatchObject({ state: "interrupted" });
    expect(settleRuns(known, { instance_id: "q-1" }).at(-1)).toMatchObject({ state: "recovered" });
  });
  it("keeps the end a run had", () => {
    for (const state of ["finished", "asking", "failed", "killed", "steered", "interrupted"]) {
      const r = recorder("1", 1);
      r.add(2, "progress", "Thinking", { state: "started" }, { msg: 1 });
      r.add(1, "progress", "", { state }, { msg: 1, run: "q-1" });
      expect(settleRuns(foldThread(r.events), { instance_id: "q-1" })).toMatchObject([{ state }]);
    }
  });
  it("draws every item of a thread once", () => {
    for (const { events } of threads) {
      for (const { items } of groupTurns(foldThread(events))) {
        const drawn = turnBlocks(items).flatMap((b) => (b.type === "steps" ? [...b.steps, b.run] : [...b.pictures, b.item]));
        expect(new Set(drawn)).toEqual(new Set(items));
        expect(drawn).toHaveLength(items.length);
      }
    }
  });
});

describe("the question at the end of an answer", () => {
  it("goes to the card", () => {
    expect(splitQuestion("Two ways.\n\nShort names, or **full** ones?\n")).toEqual({ before: "Two ways.", question: "Short names, or **full** ones?" });
    expect(splitQuestion("Which one?")).toEqual({ before: "", question: "Which one?" });
  });
  it.each([
    ["not a question", "Two ways.\n\nPick one."],
    ["a list", "Two ways.\n\n1. Is it this?"],
    ["a table", "Two ways.\n\n| a | b? |"],
    ["more than one line", "Two ways.\n\nIt is this.\nOr that?"],
    ["code", "```\nif x\n\nready?\n```"],
    ["code that does not end", "```\nif x\n\nready?"],
    ["too long", `Two ways.\n\n${"a ".repeat(200)}?`],
  ])("stays where it is when it is %s", (_, body) => {
    expect(splitQuestion(body)).toEqual({ before: body, question: null });
  });
});

describe("what stays in memory", () => {
  it("is of the last pages only", () => {
    const pages: Pages = new Map();
    const first = visit(pages, "#/");
    first.scroll.set("", 300);
    for (let n = 0; n < 19; n++) visit(pages, `#/thread/${n}`);
    // Coming back to a page makes it a recent one.
    expect(visit(pages, "#/")).toBe(first);
    for (let n = 19; n < 38; n++) visit(pages, `#/thread/${n}`);
    expect(pages.size).toBe(20);
    expect(visit(pages, "#/").scroll.get("")).toBe(300);
    expect(visit(pages, "#/thread/0").scroll.size).toBe(0);
  });

  const page = async (request: Parameters<typeof fixtureData.thread>[1]) => (await fixtureData.thread(MAIN_THREAD, request))!;
  const ids = (thread: ThreadResponse | null) => thread!.events.map((e) => e.id);
  it("keeps the earlier messages under a newer page that touches them", async () => {
    const all = await page({ limit: 500 });
    const old = { ...all, events: all.events.slice(0, -5) };
    const fresh = await page({ limit: 10 });
    const merged = mergeNewest(old, fresh);
    expect(ids(merged)).toEqual(ids(all));
    expect(merged!.has_earlier).toBe(false);
  });
  it("drops them when there would be a hole", async () => {
    const all = await page({ limit: 500 });
    const old = { ...all, events: all.events.slice(0, 5) };
    const fresh = await page({ limit: 10 });
    expect(mergeNewest(old, fresh)).toBe(fresh);
    expect(mergeNewest(old, null)).toBeNull();
    expect(mergeNewest(null, fresh)).toBe(fresh);
  });
  it("the big family is as big as the biggest real one", async () => {
    const family = (await fixtureData.thread(fakeId(5000), {}))!.family!;
    expect(family.active.length + family.counts.done).toBe(290);
    expect(family.active.length).toBeLessThan(10);
  });
});
