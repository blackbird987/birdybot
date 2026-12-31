import { describe, expect, it } from "vitest";
import type { ActiveSessions, HomeResponse, ThreadState, ThreadSummary, WaitingItem } from "../../contract";
import { NOW } from "../../fixtures/build";
import { busyHome } from "../../fixtures/home";
import { COUNTS_FOR, layOver, layOverHome, type OnItsWay } from "./overlay";
import { groupSessions } from "./sessions";

const SENT = NOW - 10;
const thread = (id: string, state: ThreadState, parent: ThreadSummary["parent"] = null): ThreadSummary => ({
  id, title: `Thread ${id}`, repo: "harbor", state, last_line: "", last_activity_at: NOW, pinned: false, pinned_at: null, target: `q-${id}`, parent,
});
const asks = (threadId: string, since: number | null = SENT - 60, kind = "your_turn"): WaitingItem => ({
  kind, key: `${kind}:${threadId}`, repo: "harbor", thread_id: threadId, title: `Thread ${threadId}`, detail: "", since, back_at: null, target: threadId && `q-${threadId}`, hidden: false, actions: [], about: [], stamp: null, busy: false, opens: null, count: 1,
});
const page = (some: Partial<ActiveSessions> = {}): ActiveSessions => ({ generated_at: NOW, waiting: [], running: [], resting: [], snoozed: [], families: [], outcomes: [], ...some });
const send = (threadId: string, at: number | null = SENT): OnItsWay => ({ threadId, title: `Thread ${threadId}`, repo: "harbor", at });
const where = (active: ActiveSessions) => {
  const { inbox, working, resting } = groupSessions(active);
  return { inbox: inbox.length, working: working.length, resting: resting.length };
};
const INBOX = { inbox: 1, working: 0, resting: 0 };
const WORKING = { inbox: 0, working: 1, resting: 0 };

describe("a session you just sent something to", () => {
  it("works, before the bot says so", () => {
    const before = page({ waiting: [asks("7")] });
    expect(where(before)).toEqual(INBOX);
    for (const at of [null, SENT, NOW]) expect(where(layOver(before, [send("7", at)]))).toEqual(WORKING);
    expect(where(layOver(page({ waiting: [asks("7", SENT, "question")] }), [send("7")]))).toEqual(WORKING);
    // Without knowing since when, it is not known to be newer.
    expect(where(layOver(page({ waiting: [asks("7", null)] }), [send("7")]))).toEqual(WORKING);
    // It was in no list at all, like one from the archive.
    expect(where(layOver(page(), [send("7")]))).toEqual(WORKING);
    // The answer itself is left as it is.
    expect(where(before)).toEqual(INBOX);
  });
  it("is back when the bot has something newer from it", () => {
    expect(where(layOver(page({ waiting: [asks("7", SENT + 1)] }), [send("7")]))).toEqual(INBOX);
  });
  it("is what the bot says as soon as it says that it runs", () => {
    const live = { ...busyHome.running[0]!, thread_id: "7", headline: "Reading" };
    for (const state of ["running", "queued", "stalled"] as const) {
      const now = page({ running: [{ ...live, state }] });
      expect(layOver(now, [send("7")])).toBe(now);
      expect(layOver(now, [send("7", null)])).toBe(now);
    }
  });
  it("is back when nothing came of it for a minute", () => {
    const at = (seconds: number) => where(layOver(page({ generated_at: SENT + seconds, waiting: [asks("7")] }), [send("7")]));
    expect(at(COUNTS_FOR)).toEqual(WORKING);
    expect(at(COUNTS_FOR + 1)).toEqual(INBOX);
    // Not while it is still on its way: nobody can tell how long that takes.
    expect(where(layOver(page({ generated_at: SENT + 9_999, waiting: [asks("7")] }), [send("7", null)]))).toEqual(WORKING);
  });
  it("is not put off any more", () => {
    const put = page({ snoozed: [{ ...asks("7"), until: NOW + 3600, when_short: false }, { ...asks("8"), until: NOW + 3600, when_short: false }] });
    const after = layOver(put, [send("7")]);
    expect(where(after)).toEqual(WORKING);
    expect(after.snoozed.map((item) => item.thread_id)).toEqual(["8"]);
  });
  it("does not rest any more, until the bot says that it does again", () => {
    const rests = (since: number) =>
      ({ id: "w-7", thread_id: "7", repo: "harbor", title: "Thread 7", why: "wake", what: "", since, until: NOW + 3600, count: 0, can: [] }) as const;
    const page7 = (since: number) => page({ resting: [{ ...rests(since), can: [] }] });
    expect(where(page7(SENT - 60))).toEqual({ ...INBOX, inbox: 0, resting: 1 });
    expect(where(layOver(page7(SENT - 60), [send("7")]))).toEqual(WORKING);
    expect(where(layOver(page7(SENT + 1), [send("7")]))).toEqual({ ...INBOX, inbox: 0, resting: 1 });
  });
  it("changes nothing on a page it is not on, or for another session", () => {
    const now = page({ waiting: [asks("7")] });
    expect(layOver(now, [])).toBe(now);
    expect(layOver(now, [send("7")], () => false)).toBe(now);
    expect(where(layOver(now, [send("8")]))).toEqual({ ...INBOX, working: 1 });
  });
});

it("a member of a family works, and the rest of it stays as it was", () => {
  const link = { thread_id: "1", title: "Thread 1", repo: "harbor", link: "branch", round: null } as const;
  const active = [thread("2", "your_turn", link), thread("3", "waiting", link)];
  const counts = { running: 0, needs_you: 1, your_turn: 1, failed: 0, resting: 0, snoozed: 0, done: 4 };
  const now = page({ waiting: [asks("2"), asks("3", SENT - 5, "question")], families: [{ parent: thread("1", "completed"), active, done: [], counts }] });
  const one = layOver(now, [send("2")]);
  expect(one.families[0]!.counts).toEqual({ ...counts, running: 1, your_turn: 0 });
  expect(one.families[0]!.active.map((t) => t.state)).toEqual(["running", "waiting"]);
  expect(where(one)).toEqual(INBOX);
  const both = layOver(now, [send("2"), send("3")]);
  expect(both.families[0]!.counts).toEqual({ ...counts, running: 2, needs_you: 0, your_turn: 0 });
  expect(where(both)).toEqual(WORKING);
});

it("the numbers of its project follow on the home page", () => {
  const item = busyHome.waiting.find((w) => w.thread_id !== null && w.kind === "question")!;
  const of = (home: HomeResponse) => {
    const { waiting, running } = home.repos.find((r) => r.name === item.repo)!;
    return { waiting, running };
  };
  const before = of(busyHome);
  const after = layOverHome(busyHome, [{ threadId: item.thread_id!, title: item.title, repo: item.repo!, at: busyHome.generated_at }]);
  expect(of(after)).toEqual({ waiting: before.waiting - 1, running: before.running + 1 });
  expect(layOverHome(busyHome, [])).toBe(busyHome);
});
