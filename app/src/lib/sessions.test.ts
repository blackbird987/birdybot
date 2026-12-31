import { describe, expect, it } from "vitest";
import type {
  ActiveSessions, FamilySummary, LiveSession, ParentLink, RestingItem, SnoozedItem, ThreadState, ThreadSummary, WaitingItem,
} from "../../contract";
import { NOW } from "../../fixtures/build";
import { doneMembers, repoPage, summaries } from "../../fixtures/home";
import {
  doneByRepo, emptyInbox, type Entry, entryOf, familyRounds, familyText, groupSessions, INBOX_FOR, isFamilyActive, noticesText, restingText,
  roundIn, sortMembers, workingText,
} from "./sessions";

const thread = (id: string, state: ThreadState = "completed", more: Partial<ThreadSummary> = {}): ThreadSummary => ({
  id, title: `Thread ${id}`, repo: "harbor", state, last_line: "", last_activity_at: NOW,
  pinned: false, pinned_at: null, target: `q-${id}`, parent: null, ...more,
});
const child = (id: string, round: number | null, state?: ThreadState, repo = "harbor"): ThreadSummary => {
  const link: ParentLink["link"] = round === null ? "branch" : "spawn";
  return thread(id, state, { repo, parent: { thread_id: "1", title: "Thread 1", repo: "harbor", link, round } });
};
const waits = (threadId: string | null, kind: string, ago = 60): WaitingItem => ({
  kind, key: `${kind}:${threadId}`, repo: "harbor", thread_id: threadId, title: `Thread ${threadId}`, detail: "",
  since: NOW - ago, back_at: null, target: null, hidden: false, actions: [], about: [], stamp: null, busy: false, opens: null, count: 1,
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
      running: count("running") + count("queued"), needs_you: count("waiting"), your_turn: count("your_turn"), failed: count("failed"),
      resting: count("resting"), snoozed: count("snoozed"), done: done.reduce((sum, d) => sum + d.count, 0),
    },
  };
};
const NOTHING: ActiveSessions = { generated_at: NOW, waiting: [], running: [], resting: [], snoozed: [], families: [], outcomes: [] };
const group = (some: Partial<ActiveSessions>, threads?: ThreadSummary[]) => {
  const { inbox, working, resting, pinned, bot, notices } = groupSessions({ ...NOTHING, ...some }, threads);
  const keys = (entries: Entry[]) => entries.map((e) => e.key);
  return { inbox: keys(inbox), working: keys(working), resting: keys(resting), pinned: keys(pinned), bot: bot.map((item) => item.key), notices: notices.map((item) => item.key) };
};
const NONE = { inbox: [], working: [], resting: [], pinned: [], bot: [], notices: [] };
/** Wakes by itself. */
const rests = (threadId: string, until: number | null = NOW + 3600, more: Partial<RestingItem> = {}): RestingItem => ({
  id: `w-${threadId}`, thread_id: threadId, repo: "harbor", title: `Thread ${threadId}`, why: "wake", what: "", since: NOW - 60, until, count: 0, can: [], ...more,
});
/** Put off for an hour. */
const off = (threadId: string, kind = "your_turn", ago = 60): SnoozedItem => ({ ...waits(threadId, kind, ago), until: NOW + 3600, when_short: false });

describe("which group a session is in", () => {
  it("what asks and what is answered in one list, the newest first", () => {
    const waiting = [waits("7", "your_turn", 30), waits("8", "question", 90), waits("9", "from_a_later_bot", 60), waits("10", "failed_run", 10)];
    expect(group({ waiting })).toEqual({ ...NONE, inbox: ["10", "7", "9", "8"] });
  });
  it("once, and at work it is not your turn", () => {
    expect(group({ waiting: [waits("7", "your_turn"), waits("7", "question"), waits("8", "your_turn")], running: [runs("7"), runs("8")] }))
      .toEqual({ ...NONE, inbox: ["7"], working: ["8"] });
  });
  it("shows the most pressing thing first, and stands where the newest puts it", () => {
    const waiting = [waits("7", "question", 500), waits("7", "open_items", 20), waits("8", "your_turn", 60)];
    const { inbox } = groupSessions({ ...NOTHING, waiting });
    expect(inbox.map((e) => [e.key, e.waiting.map((item) => item.kind)])).toEqual([["7", ["question", "open_items"]], ["8", ["your_turn"]]]);
  });
  it.each(["question", "failed_run", "choice_pick", "ready_to_merge", "open_items", "your_turn"])("a session leaves it after two days: %s", (kind) => {
    expect(group({ waiting: [waits("7", kind, INBOX_FOR), waits("8", kind, INBOX_FOR + 1)] })).toEqual({ ...NONE, inbox: ["7"] });
  });
  it("one that was put off counts from when it came back", () => {
    const old = 30 * 86_400;
    const back = (kind: string, ago: number) => group({ waiting: [{ ...waits("7", kind, old), back_at: NOW - ago }] });
    for (const kind of ["your_turn", "failed_run", "question"]) {
      expect(back(kind, INBOX_FOR)).toEqual({ ...NONE, inbox: ["7"] });
      expect(back(kind, INBOX_FOR + 1)).toEqual(NONE);
    }
    // Something new after it came back makes it younger, never older.
    expect(group({ waiting: [{ ...waits("7", "your_turn", 60), back_at: NOW - old }] })).toEqual({ ...NONE, inbox: ["7"] });
    // It is the newest one on the list again.
    const waiting = [waits("8", "your_turn", 120), { ...waits("7", "your_turn", old), back_at: NOW - 60 }, waits("9", "your_turn", 90)];
    expect(group({ waiting }).inbox).toEqual(["7", "9", "8"]);
  });
  it("what is not a session has its own line, and does not get too old", () => {
    const waiting = [waits(null, "update_ready", 9 * 86_400), waits(null, "deploy"), waits("7", "account"), waits(null, "question")];
    expect(group({ waiting })).toEqual({ ...NONE, bot: ["account:7"], notices: ["update_ready:null", "deploy:null", "question:null"] });
  });
  it("what the bot has to say itself stands together: what asks first, then the newest, and never too old", () => {
    const waiting = [
      waits(null, "notice_news", 5), waits("7", "notice_wrong", 9 * 86_400), waits("8", "notice_wrong", 60), waits(null, "notice_ask", 500), waits("9", "account", 900),
    ];
    // One that belongs to a session does not put that session in the inbox.
    expect(group({ waiting })).toEqual({ ...NONE, bot: ["account:9", "notice_ask:null", "notice_wrong:8", "notice_wrong:7", "notice_news:null"] });
  });
  it("one that goes on by itself, the first to do so first", () => {
    const resting = [rests("7", null), rests("8", NOW + 900), rests("9", NOW + 60)];
    expect(group({ resting })).toEqual({ ...NONE, resting: ["9", "8", "7"] });
  });
  it("one that goes on by itself and asks as well is in the inbox", () => {
    expect(group({ resting: [rests("7")], waiting: [waits("7", "question")] })).toEqual({ ...NONE, inbox: ["7"] });
  });
  it("one that is put off is only under what is", () => {
    const threads = [thread("7", "snoozed", { pinned: true }), thread("8", "completed", { pinned: true })];
    expect(group({ snoozed: [off("7")] }, threads)).toEqual({ ...NONE, pinned: ["8"] });
  });
  it("one without a time is new", () => {
    expect(group({ waiting: [waits("8", "your_turn"), { ...waits("7", "your_turn"), since: null }] })).toEqual({ ...NONE, inbox: ["7", "8"] });
  });
  it("one that waits for its place counts as working", () => {
    expect(group({ running: [{ ...runs("7"), state: "queued" }] })).toEqual({ ...NONE, working: ["7"] });
  });
  it("a project's page keeps the pinned ones together, the one pinned first on top", () => {
    const threads = ["7", "8", "9", "10"].map((id, n) => thread(id, "completed", { pinned: true, pinned_at: NOW - n }));
    const page = { ...NOTHING, running: [runs("8")], waiting: [waits("9", "input")], resting: [] };
    const groups = groupSessions(page, threads, true);
    expect(groups.pinned.map(({ key }) => key)).toEqual(["10", "8", "7"]);
    expect(groups.inbox.map(({ key }) => key)).toEqual(["9"]);
    expect(groups.working).toEqual([]);
  });
  it("a pinned one has its own when nothing is going on", () => {
    const threads = [thread("7", "completed", { pinned: true }), thread("8", "running", { pinned: true }), thread("9")];
    expect(group({ running: [runs("8")] }, threads)).toEqual({ ...NONE, working: ["8"], pinned: ["7"] });
  });
});

describe("the line for what works", () => {
  const all = (running: LiveSession[], families: FamilySummary[] = []) =>
    workingText(groupSessions({ ...NOTHING, running, families }).working);
  it("names what is not simply working", () => {
    expect(all([runs("7"), runs("8")])).toBe("2 working");
    expect(all([runs("7"), { ...runs("8"), state: "stalled" }, { ...runs("9"), state: "queued" }])).toBe("1 working, 1 stalled, 1 queued");
    expect(all([{ ...runs("9"), state: "queued" }])).toBe("1 queued");
  });
  it("counts the members of a family, also when only the family itself says that they run", () => {
    const members = [child("2", 1, "running"), child("3", 1, "running")];
    expect(all([runs("2"), runs("3"), runs("7")], [family(members)])).toBe("3 working");
    expect(all([], [family(members)])).toBe("2 working");
  });
});

it("the line for what goes on by itself names the first to do so", () => {
  const says = (...resting: RestingItem[]) => restingText(groupSessions({ ...NOTHING, resting }).resting, NOW);
  const half = new Date(NOW * 1000);
  half.setMinutes(half.getMinutes() + 30);
  const clock = half.toTimeString().slice(0, 5);
  expect(says(rests("7", null))).toBe("1 waiting");
  expect(says(rests("7", null), rests("8", NOW + 1800))).toBe(`2 waiting, next at ${clock}`);
  expect(says(rests("7", NOW - 5), rests("8", NOW + 1800))).toBe("2 waiting, next any moment");
});

it("the line for what is not a session says what it is", () => {
  const says = (...kinds: string[]) => noticesText(kinds.map((kind) => waits(null, kind)));
  expect(says("deploy", "account", "deploy", "deploy")).toBe("3 deploys, 1 account");
  expect(says("update_ready", "peer_run_once")).toBe("1 bot update, 1 question from another machine");
  expect(says("deploy", "from_a_later_bot", "question")).toBe("1 deploy, 2 more");
});

it("an empty inbox says what is true of the rest", () => {
  const says = (some: Partial<ActiveSessions>, notSent = 0, threads: ThreadSummary[] = []) =>
    emptyInbox(groupSessions({ ...NOTHING, ...some }, threads), notSent);
  expect(says({})).toBe("Nothing needs you and nothing is running");
  expect(says({}, 0, [thread("7", "completed", { pinned: true })])).toBe("Nothing needs you and nothing is running");
  expect(says({ running: [runs("7")] })).toBe("Nothing needs you right now");
  expect(says({ waiting: [waits("7", "your_turn")] })).toBeNull();
  expect(says({ waiting: [waits("7", "question")] })).toBeNull();
  expect(says({}, 1)).toBeNull();
  expect(says({ snoozed: [off("7")] })).toBe("Nothing needs you right now");
  expect(says({ resting: [rests("7")] })).toBe("Nothing needs you right now");
  expect(says({ waiting: [waits(null, "deploy")] })).toBe("No session needs you right now");
});

it("a new line of output does not move a row", () => {
  const threads = ["7", "8", "9"].map((id) => thread(id, "running"));
  const running = [runs("7", 300), runs("8", 100), runs("9", 200)];
  const before = group({ running }, threads);
  expect(before.working).toEqual(["8", "9", "7"]);
  const later = threads.map((t) => ({ ...t, last_activity_at: NOW - Number(t.id), last_line: "More" }));
  const talking = running.map((s) => ({ ...s, headline: "Now this", activity: `${s.thread_id} of 9` })).reverse();
  expect(group({ running: talking }, later.reverse())).toEqual(before);
});

describe("a family", () => {
  const members = [child("2", 1, "running"), child("3", 1, "waiting"), child("4", 2, "your_turn")];
  it("is one entry, wherever its members are", () => {
    const active = { families: [family(members)], waiting: [waits("3", "question"), waits("4", "your_turn")], running: [runs("2")] };
    expect(group(active, [thread("1"), ...members])).toEqual({ ...NONE, inbox: ["1"] });
  });
  it("only waits for the sessions it started, as long as one of them works", () => {
    for (const state of ["running", "queued"] as const) {
      expect(group({ families: [family([child("2", 1, state)])], waiting: [waits("1", "your_turn")] })).toEqual({ ...NONE, working: ["1"] });
    }
    // The one it waits for goes on by itself, so it does too.
    expect(group({ families: [family([child("2", 1, "resting")])], waiting: [waits("1", "your_turn")], resting: [rests("2")] }))
      .toEqual({ ...NONE, resting: ["1"] });
    // Another repo makes no difference, and neither does one that is done.
    const mixed = [child("2", 1, "completed"), child("3", 1, "running", "kettle")];
    expect(group({ families: [family(mixed)], waiting: [waits("1", "your_turn")] })).toEqual({ ...NONE, working: ["1"] });
    expect(group({ families: [family([mixed[0]!])], waiting: [waits("1", "your_turn")] })).toEqual({ ...NONE, inbox: ["1"] });
  });
  it("does not hide an answer behind another member that works", () => {
    // In a branch, while the session it came from works, and while its sibling does.
    const [answered, busy] = [child("5", null, "your_turn"), child("6", null, "running")];
    const turn = [waits("5", "your_turn")];
    expect(group({ families: [family([answered, busy])], waiting: turn, running: [runs("6")] })).toEqual({ ...NONE, inbox: ["1"] });
    expect(group({ families: [family([answered])], waiting: turn, running: [runs("1")] })).toEqual({ ...NONE, inbox: ["1"] });
    // The parent answered, and a branch of it works: that is not one it waits for.
    expect(group({ families: [family([busy])], waiting: [waits("1", "your_turn")], running: [runs("6")] })).toEqual({ ...NONE, inbox: ["1"] });
    // The one that answered started others itself.
    const link: ParentLink = { thread_id: "5", title: "Thread 5", repo: "harbor", link: "spawn", round: 1 };
    const helper = thread("50", "running", { parent: link });
    expect(group({ families: [family([answered, helper])], waiting: turn })).toEqual({ ...NONE, working: ["1"] });
    expect(isFamilyActive(family([answered, helper]), { ...NOTHING, waiting: turn })).toBe(true);
  });
  it("goes to the archive when nothing goes on, unless its parent is pinned", () => {
    const over = family([], [{ round: 1, repo: "harbor", count: 4 }]);
    expect(isFamilyActive(over, NOTHING)).toBe(false);
    expect(isFamilyActive({ ...over, parent: thread("1", "completed", { pinned: true }) }, NOTHING)).toBe(true);
    expect(isFamilyActive(family([members[0]!]), NOTHING)).toBe(true);
    expect(isFamilyActive(over, { ...NOTHING, waiting: [waits("1", "your_turn")] })).toBe(true);
    // Another session that runs says nothing about this family.
    expect(isFamilyActive(over, { ...NOTHING, running: [runs("50")] })).toBe(false);
  });
  it("is active as long as one of it is put off, and shows no row for that alone", () => {
    const later = family([child("2", null, "snoozed")]);
    expect(isFamilyActive(later, { ...NOTHING, snoozed: [off("2")] })).toBe(true);
    expect(isFamilyActive(family([]), { ...NOTHING, snoozed: [off("1")] })).toBe(true);
    expect(isFamilyActive(family([]), { ...NOTHING, snoozed: [off("50")] })).toBe(false);
    expect(group({ families: [later], snoozed: [off("2")] })).toEqual(NONE);
    expect(familyText(later)).toBe("1 snoozed");
    // The others of it go on.
    const both = family([child("2", null, "snoozed"), child("3", null, "waiting")]);
    expect(group({ families: [both], snoozed: [off("2")], waiting: [waits("3", "question")] })).toEqual({ ...NONE, inbox: ["1"] });
  });
  it("says how it stands in one line, without what there is none of", () => {
    expect(familyText(family(members, [{ round: 1, repo: "harbor", count: 24 }]))).toBe("1 needs you, 1 running, 1 your turn, 24 done");
    expect(familyText(family([child("2", 1, "running"), child("3", 1, "running")]))).toBe("2 running");
    expect(familyText(family([child("2", 1, "running"), child("3", 1, "resting")]))).toBe("1 running, 1 waiting");
    expect(familyText(family([]))).toBe("no members");
  });
  it("puts what is active first in it, then the newest", () => {
    const some = [child("6", 1, "resting"), child("9", 1, "failed"), child("10", 1, "running"), child("8", 1, "running"), child("7", 1, "waiting")];
    expect(sortMembers(some).map((m) => m.id)).toEqual(["7", "10", "8", "9", "6"]);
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
  const { inbox, working, resting, pinned } = groupSessions(page, page.threads);
  const rows = [...inbox, ...working, ...resting, ...pinned];
  const inFamily = rows.flatMap((e) => (e.family ? [...e.family.active, ...doneMembers(e.family)] : [])).map((t) => t.id);
  const ids = [...rows.map((e) => e.key), ...inFamily, ...page.archive.map((e) => e.thread.id)];
  expect(ids.filter((id, n) => ids.indexOf(id) !== n)).toEqual([]);
});

describe("one session by itself", () => {
  it("is the same row as in the list, for one without a family", () => {
    const page = repoPage("harbor")!;
    const { inbox, working, resting } = groupSessions(page);
    let checked = 0;
    for (const entry of [...inbox, ...working, ...resting]) {
      const thread = summaries.find(({ id }) => id === entry.key);
      if (!thread || entry.family) continue;
      const { waiting, live, resting: later } = entryOf(page, thread);
      expect({ waiting, live, resting: later }).toEqual({ waiting: entry.waiting, live: entry.live, resting: entry.resting });
      checked += 1;
    }
    expect(checked).toBeGreaterThan(1);
  });
});
