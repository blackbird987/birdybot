import { describe, expect, it } from "vitest";
import type { ActiveSessions, FamilySummary, LiveSession, ParentLink, ThreadState, ThreadSummary, WaitingItem } from "../../contract";
import { NOW } from "../../fixtures/build";
import { doneMembers, repoPage } from "../../fixtures/home";
import {
  doneByRepo, type Entry, FAILED_FOR, familyRounds, familyText, groupSessions, isFamilyActive, roundIn, sortMembers, YOUR_TURN_FOR,
} from "./sessions";

const thread = (id: string, state: ThreadState = "completed", more: Partial<ThreadSummary> = {}): ThreadSummary => ({
  id, title: `Thread ${id}`, repo: "harbor", state, last_line: "", last_activity_at: NOW, discord_url: "https://discord.com/x",
  pinned: false, parent: null, ...more,
});
const child = (id: string, round: number | null, state?: ThreadState, repo = "harbor"): ThreadSummary => {
  const link: ParentLink["link"] = round === null ? "branch" : "spawn";
  return thread(id, state, { repo, parent: { thread_id: "1", title: "Thread 1", repo: "harbor", link, round } });
};
const waits = (threadId: string | null, kind: string, ago = 60): WaitingItem => ({
  kind, key: `${kind}:${threadId}`, repo: "harbor", thread_id: threadId, title: `Thread ${threadId}`, detail: "",
  since: NOW - ago, hidden: false, discord_url: null,
});
const runs = (threadId: string, ago = 60, headline = ""): LiveSession => ({
  instance_id: `q-${threadId}`, thread_id: threadId, repo: "harbor", title: `Thread ${threadId}`, headline, activity: "",
  started_at: NOW - ago, context_pct: null, state: "running",
});
const family = (active: ThreadSummary[], done: FamilySummary["done"] = []): FamilySummary => {
  const count = (state: ThreadState) => active.filter((t) => t.state === state).length;
  return {
    parent: thread("1"), active, done,
    counts: {
      running: count("running"), needs_you: count("waiting"), your_turn: count("your_turn"), failed: count("failed"),
      done: done.reduce((sum, d) => sum + d.count, 0),
    },
  };
};
const group = (some: Partial<ActiveSessions>, threads?: ThreadSummary[]) => {
  const groups = groupSessions({ generated_at: NOW, waiting: [], running: [], families: [], ...some }, threads);
  const { needsYou, running, yourTurn, pinned } = groups;
  const keys = (entries: Entry[]) => entries.map((e) => e.key);
  return { needsYou: keys(needsYou), running: keys(running), yourTurn: keys(yourTurn), pinned: keys(pinned) };
};
const NONE = { needsYou: [], running: [], yourTurn: [], pinned: [] };

describe("which group a session is in", () => {
  it("your turn apart from everything else that waits", () => {
    expect(group({ waiting: [waits("7", "your_turn"), waits("8", "question"), waits("9", "from_a_later_bot")] }))
      .toEqual({ ...NONE, needsYou: ["8", "9"], yourTurn: ["7"] });
  });
  it("once, in the most pressing one", () => {
    expect(group({ waiting: [waits("7", "your_turn"), waits("7", "question"), waits("8", "your_turn")], running: [runs("7"), runs("8")] }))
      .toEqual({ ...NONE, needsYou: ["7"], running: ["8"] });
  });
  it("a failed one needs you for three days", () => {
    expect(group({ waiting: [waits("7", "failed_run", FAILED_FOR), waits("8", "failed_run", FAILED_FOR + 1)] }))
      .toEqual({ ...NONE, needsYou: ["7"] });
  });
  it("it is your turn for two days", () => {
    expect(group({ waiting: [waits("7", "your_turn", YOUR_TURN_FOR), waits("8", "your_turn", YOUR_TURN_FOR + 1)] }))
      .toEqual({ ...NONE, yourTurn: ["7"] });
  });
  it("what needs you does not go away by itself", () => {
    expect(group({ waiting: [waits("7", "question", 90 * 86_400)] })).toEqual({ ...NONE, needsYou: ["7"] });
  });
  it("also without a thread, or without knowing since when", () => {
    expect(group({ waiting: [waits(null, "update_ready"), { ...waits("7", "your_turn"), since: null }] }))
      .toEqual({ ...NONE, needsYou: ["update_ready:null"], yourTurn: ["7"] });
  });
  it("one that waits for its place counts as running", () => {
    expect(group({ running: [{ ...runs("7"), state: "queued" }] })).toEqual({ ...NONE, running: ["7"] });
  });
  it("a pinned one has its own when nothing is going on", () => {
    const threads = [thread("7", "completed", { pinned: true }), thread("8", "running", { pinned: true }), thread("9")];
    expect(group({ running: [runs("8")] }, threads)).toEqual({ ...NONE, running: ["8"], pinned: ["7"] });
  });
});

it("a new line of output does not move a row", () => {
  const threads = ["7", "8", "9"].map((id) => thread(id, "running"));
  const running = [runs("7", 300), runs("8", 100), runs("9", 200)];
  const before = group({ running }, threads);
  expect(before.running).toEqual(["8", "9", "7"]);
  const later = threads.map((t) => ({ ...t, last_activity_at: NOW - Number(t.id), last_line: "More" }));
  const talking = running.map((s) => ({ ...s, headline: "Now this", activity: `${s.thread_id} of 9` })).reverse();
  expect(group({ running: talking }, later.reverse())).toEqual(before);
});

describe("a family", () => {
  const members = [child("2", 1, "running"), child("3", 1, "waiting"), child("4", 2, "your_turn")];
  it("is one entry, wherever its members are", () => {
    const active = { families: [family(members)], waiting: [waits("3", "question"), waits("4", "your_turn")], running: [runs("2")] };
    expect(group(active, [thread("1"), ...members])).toEqual({ ...NONE, needsYou: ["1"] });
  });
  it("runs while any member runs", () => {
    expect(group({ families: [family([members[0]!])], waiting: [waits("1", "your_turn")] })).toEqual({ ...NONE, running: ["1"] });
  });
  it("goes to the archive when nothing goes on, unless its parent is pinned", () => {
    const nothing: ActiveSessions = { generated_at: NOW, waiting: [], running: [], families: [] };
    const over = family([], [{ round: 1, repo: "harbor", count: 4 }]);
    expect(isFamilyActive(over, nothing)).toBe(false);
    expect(isFamilyActive({ ...over, parent: thread("1", "completed", { pinned: true }) }, nothing)).toBe(true);
    expect(isFamilyActive(family([members[0]!]), nothing)).toBe(true);
    expect(isFamilyActive(over, { ...nothing, waiting: [waits("1", "your_turn")] })).toBe(true);
    // Another session that runs says nothing about this family.
    expect(isFamilyActive(over, { ...nothing, running: [runs("50")] })).toBe(false);
  });
  it("says how it stands in one line, without what there is none of", () => {
    expect(familyText(family(members, [{ round: 1, repo: "harbor", count: 24 }]))).toBe("1 needs you, 1 running, 1 your turn, 24 done");
    expect(familyText(family([child("2", 1, "running"), child("3", 1, "running")]))).toBe("2 running");
    expect(familyText(family([]))).toBe("no members");
  });
  it("puts what is active first in it, then the newest", () => {
    const some = [child("9", 1, "failed"), child("10", 1, "running"), child("8", 1, "running"), child("7", 1, "waiting")];
    expect(sortMembers(some).map((m) => m.id)).toEqual(["7", "10", "8", "9"]);
  });
  it("comes in rounds, the newest first and the branches last", () => {
    const done = [{ round: 1, repo: "harbor", count: 2 }, { round: 3, repo: "kettle", count: 1 }, { round: null, repo: "harbor", count: 1 }];
    const rounds = familyRounds(family([...members, child("6", null, "running")], done), thread("1"));
    expect(rounds.map(({ round, active, done: rest }) => [round, active.map((m) => m.id), rest.length])).toEqual([
      [3, [], 1], [2, ["4"], 0], [1, ["3", "2"], 1], [null, ["6"], 1],
    ]);
  });
  it("gives the member you are reading its own row, and counts it once", () => {
    const one = family([child("5", 2, "running")], [
      { round: 2, repo: "harbor", count: 1 }, { round: 2, repo: "kettle", count: 3 }, { round: 1, repo: "harbor", count: 2 },
    ]);
    const seen = (here: ThreadSummary) =>
      familyRounds(one, here).map(({ active, done }) => [active.map((m) => m.id), doneByRepo(done)]);
    const kettle = { repo: "kettle", count: 3 };
    const harbor = (count: number) => ({ repo: "harbor", count });
    expect(seen(thread("1"))).toEqual([[["5"], [kettle, harbor(1)]], [[], [harbor(2)]]]);
    expect(seen(child("5", 2, "running"))).toEqual(seen(thread("1")));
    expect(seen(child("4", 2))).toEqual([[["5", "4"], [kettle]], [[], [harbor(2)]]]);
    expect(seen(child("3", 1))).toEqual([[["5"], [kettle, harbor(1)]], [["3"], [harbor(1)]]]);
  });
  it("does not mix in the rounds of a member that started others itself", () => {
    const parent: ParentLink = { thread_id: "2", title: "Thread 2", repo: "harbor", link: "spawn", round: 1 };
    const helper = thread("20", "running", { parent });
    const one = family([child("2", 1, "running"), helper]);
    expect(roundIn(one, helper)).toBe(null);
    expect(familyRounds(one, thread("1")).map(({ round, active }) => [round, active.map((m) => m.id)])).toEqual([
      [1, ["2"]], [null, ["20"]],
    ]);
  });
  it("counts what is done per project over all rounds", () => {
    expect(doneByRepo([
      { round: 1, repo: "kettle", count: 2 }, { round: 1, repo: "harbor", count: 3 }, { round: 2, repo: "kettle", count: 2 },
    ])).toEqual([{ repo: "kettle", count: 4 }, { repo: "harbor", count: 3 }]);
  });
});

/** The sample pages follow the same rules, so a screen that looks wrong is wrong. */
it.each(["tide-tables", "harbor", "moss-atlas", "copper-fox", "paper-lantern", "kettle"])("nothing is on a project's page twice: %s", (name) => {
  const page = repoPage(name)!;
  const groups = groupSessions(page, page.threads);
  const rows = Object.values(groups).flat();
  const inFamily = rows.flatMap((e) => (e.family ? [...e.family.active, ...doneMembers(e.family)] : [])).map((t) => t.id);
  const ids = [...rows.map((e) => e.key), ...inFamily, ...page.archive.map((e) => e.thread.id)];
  expect(ids.filter((id, n) => ids.indexOf(id) !== n)).toEqual([]);
});
