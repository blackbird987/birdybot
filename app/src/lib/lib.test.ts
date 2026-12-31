import { afterEach, describe, expect, it, vi } from "vitest";
import type { WaitingItem } from "../../contract";
import { choices, NOW, recorder } from "../../fixtures/build";
import { fixtureData } from "../../fixtures/client";
import { busyHome, MAIN_THREAD } from "../../fixtures/home";
import { mainThread } from "../../fixtures/main-thread";
import { copyText } from "./copy";
import { threadFacts } from "./facts";
import { foldThread } from "./fold";
import { ago, bytes, duration, headline, minutes, shortAgo } from "./format";
import { safeUrl } from "./links";
import { PROJECT_COLORS, projectColor } from "./project";
import { askHref, familyHref, homeHref, liveHref, newHref, pageAddress, parseRoute, pictureHref, projectsHref, repoHref, rowHref, searchHref, threadHref } from "./router";
import { asksOwner } from "./turns";
import { noticeText, sortWaiting, WAITING_KINDS, waitingLabel, waitingText } from "./waiting";

describe("copyText", () => {
  // jsdom has neither of the two ways.
  const execCommand = vi.fn<(command: string) => boolean>();
  const clipboard = (writeText?: () => Promise<void>) =>
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: writeText && { writeText } });
  document.execCommand = execCommand;
  afterEach(() => {
    clipboard();
    execCommand.mockReset();
  });

  it("uses a hidden textarea when there is no clipboard", async () => {
    let copied = "";
    execCommand.mockImplementation(() => {
      copied = (document.activeElement as HTMLTextAreaElement).value;
      return true;
    });
    expect(navigator.clipboard).toBeUndefined();
    expect(await copyText("two\nlines")).toBe(true);
    expect(copied).toBe("two\nlines");
    expect(document.querySelector("textarea")).toBeNull();
  });
  it("says so when that fails", async () => {
    execCommand.mockReturnValue(false);
    expect(await copyText("x")).toBe(false);
    execCommand.mockImplementation(() => {
      throw new Error("not allowed");
    });
    expect(await copyText("x")).toBe(false);
    expect(document.querySelector("textarea")).toBeNull();
  });
  it("prefers the clipboard, and falls back when it refuses", async () => {
    clipboard(async () => {});
    expect(await copyText("x")).toBe(true);
    expect(execCommand).not.toHaveBeenCalled();
    clipboard(async () => Promise.reject(new Error("no")));
    execCommand.mockReturnValue(true);
    expect(await copyText("x")).toBe(true);
  });
});

it("only opens http and https addresses", () => {
  expect(safeUrl("https://example.com/a?b=1")).toBe("https://example.com/a?b=1");
  expect(safeUrl("discord://channels/1")).toBeNull();
  for (const bad of ["javascript:alert(1)", " JavaScript:alert(1)", "java\nscript:alert(1)", "data:text/html,x", "file:///x", "/x", "x", "", undefined, 3]) {
    expect(safeUrl(bad), String(bad)).toBeNull();
  }
});

describe("addresses", () => {
  it("leads there and back", () => {
    expect(parseRoute("")).toEqual({ page: "home", sample: "busy", view: "inbox" });
    expect(parseRoute(homeHref())).toEqual({ page: "home", sample: "busy", view: "inbox" });
    expect(parseRoute(homeHref("empty"))).toEqual({ page: "home", sample: "empty", view: "inbox" });
    expect(parseRoute(projectsHref())).toEqual({ page: "home", sample: "busy", view: "projects" });
    expect(parseRoute(projectsHref("empty"))).toEqual({ page: "home", sample: "empty", view: "projects" });
    expect(parseRoute(searchHref())).toEqual({ page: "search", project: null });
    expect(parseRoute(searchHref("a b&c"))).toEqual({ page: "search", project: "a b&c" });
    expect(pageAddress(parseRoute(searchHref("one")))).toBe(searchHref());
    expect(parseRoute(threadHref("12"))).toEqual({ page: "thread", id: "12", at: null, family: false, picture: null });
    expect(parseRoute(familyHref("12"))).toEqual({ page: "thread", id: "12", at: null, family: true, picture: null });
  });
  it("leads to something that was said, and keeps that with what opens on top of it", () => {
    for (const at of [46_012, "900000000000005007"]) {
      const place = { page: "thread", id: "12", at };
      expect(parseRoute(threadHref("12", at))).toEqual({ ...place, family: false, picture: null });
      expect(parseRoute(familyHref("12", at))).toEqual({ ...place, family: true, picture: null });
      const picture = { event: 46_020, at: 1 };
      expect(parseRoute(pictureHref("12", picture, at))).toEqual({ ...place, family: false, picture });
      for (const href of [familyHref("12", at), pictureHref("12", picture, at)]) {
        expect(pageAddress(parseRoute(href))).toBe(threadHref("12", at));
      }
    }
    expect(pageAddress(parseRoute(threadHref("12")))).toBe(threadHref("12"));
    expect(threadHref("12", 46_012)).not.toBe(threadHref("12"));
    for (const at of ["", "0", "-4", "1.5", "old-", "old-x", "4e3", "new", "9".repeat(20)]) {
      expect(parseRoute(`#/thread/12?at=${at}`), at).toMatchObject({ page: "thread", id: "12", at: null });
    }
  });
  it.each(["harbor", "a b", "a/b", "50%", "what?", "#1", "ünï", "..", "home", "live", "ask", "new"])("keeps the name of a project whole: %s", (name) => {
    const row = { card: "scans", row: `${name}/live/2?card=x&row=1+1` };
    expect(parseRoute(repoHref(name))).toEqual({ page: "repo", name, tab: "sessions" });
    expect(parseRoute(liveHref(name))).toEqual({ page: "repo", name, tab: "live" });
    expect(parseRoute(rowHref(name, row))).toEqual({ page: "row", name, ...row });
    expect(parseRoute(newHref(name))).toEqual({ page: "new", name });
    expect(parseRoute(askHref(name))).toEqual({ page: "ask", name, about: null });
    expect(parseRoute(askHref(name, row))).toEqual({ page: "ask", name, about: row });
    for (const href of [rowHref(name, row), newHref(name), askHref(name), askHref(name, row)]) expect(pageAddress(parseRoute(href))).toBe(href);
    // Two tabs of one page.
    expect(pageAddress(parseRoute(liveHref(name)))).toBe(repoHref(name));
  });
  it.each([
    ["#/dense/home", "#/"], ["#/conversation/home?sample=empty", "#/?sample=empty"], ["#/dashboard/thread/12", "#/thread/12"],
  ])("still knows the old one: %s", (old, now) => {
    expect(pageAddress(parseRoute(old))).toBe(now);
  });
  it.each([
    "#/nope", "#/home", "#/dense", "#/dense/thread", "#/dense/nope", "#/dense/home/1", "#/nope/home", "#/thread", "#/thread/x",
    "#/thread/1/2", "#/repo", "#/repo/", "#/repo/a/b", "#/repo/%", "#/repo/%E0%A4%A",
    "#/repo/a/live/b", "#/repo/a/live/b/%", "#/repo/a/live/b/c/d", "#/repo/a/ask/b", "#/repo/a/new/b", "#/repo/a/nope",
  ])("has no page for %s", (bad) => {
    expect(parseRoute(bad)).toEqual({ page: "unknown" });
  });
  it("has one address for a thread, also with its family open", () => {
    expect(pageAddress(parseRoute(familyHref("12")))).toBe(threadHref("12"));
    expect(pageAddress({ page: "unknown" })).toBeNull();
  });
});

it("gives a project one colour, whatever else there is", () => {
  // Written out: a change here would repaint every project.
  expect(["harbor", "tide-tables", "moss-atlas", ""].map(projectColor)).toEqual(["steel", "cyan", "blue", "cyan"]);
  const all = new Set(Array.from({ length: 60 }, (_, n) => projectColor(`project-${n}`)));
  expect([...all].sort()).toEqual([...PROJECT_COLORS].sort());
});

it("writes times, lengths and sizes", () => {
  expect([10, 300, 3 * 3600, 2 * 86_400, 21 * 86_400].map((s) => shortAgo(NOW - s, NOW))).toEqual(["now", "5m", "3h", "2d", "3w"]);
  expect(ago(NOW + 7200, NOW)).toBe("in 2h");
  expect(ago(NOW, NOW)).toBe("just now");
  expect([45, 725, 7800, -3].map(duration)).toEqual(["45s", "12m 05s", "2h 10m", "0s"]);
  expect([45, 59.6, 725, 840, 3599.6, 7800].map(minutes)).toEqual(["45s", "1 min", "12 min", "14 min", "1h 00m", "2h 10m"]);
  expect([500, 2048, 3 * 1024 * 1024].map(bytes)).toEqual(["500 B", "2 KB", "3.0 MB"]);
});

it("finds the line that says something", () => {
  expect(headline("```\ncode\n```\n\n---\n## **Done:** see [the log](https://x.y)\nmore")).toBe("Done: see the log");
  expect(headline("-# About: Live, Tides")).toBe("About: Live, Tides");
  expect(headline("")).toBe("");
});

describe("waiting items", () => {
  it("sorts by kind, then the longest wait, and unknown kinds last", () => {
    const sorted = sortWaiting(busyHome.waiting);
    expect(sorted).toHaveLength(49);
    expect(sorted.at(-1)!.kind in WAITING_KINDS).toBe(false);
    const known = Object.keys(WAITING_KINDS);
    const ranks = sorted.slice(0, -1).map((item) => known.indexOf(item.kind));
    expect(ranks).toEqual(ranks.toSorted((a, b) => a - b));
    for (const kind of known) {
      const since = sorted.filter((item) => item.kind === kind).map((item) => item.since!);
      expect(since, kind).toEqual(since.toSorted((a, b) => a - b));
    }
  });
  it("names a kind it does not know", () => {
    expect(waitingLabel("calendar_conflict")).toBe("Calendar conflict");
    expect(waitingLabel("toString")).toBe("ToString");
  });
});

describe("facts of a thread", () => {
  it("adds up the answers", () => {
    const facts = threadFacts(foldThread(mainThread.events));
    expect(facts.cost).toBeCloseTo(10.1435);
    expect(facts.branch).toBe("work/t-902");
  });
  it("asks only what can be answered in the conversation itself", () => {
    const r = recorder("1", 1);
    r.add(9, "result", "Which one?", { buttons: [choices("q-1", "A", "B"), [{ label: "Mode", data: "mode:q-1" }]] }, { msg: 1 });
    // What else can be done now is up to the bot: an old message only knows what could be done then.
    r.add(8, "message", "Held.", { buttons: [[{ label: "Merge", data: "merge:1" }, { label: "Done", data: "done:1" }]] }, { msg: 2 });
    expect(foldThread(r.events).map(asksOwner)).toEqual([true, false]);
  });
  it("knows no cost when nobody named one", () => {
    expect(threadFacts([])).toEqual({ cost: null, branch: null });
  });
});

describe("the sample client pages like the server will", () => {
  const page = async (request: Parameters<typeof fixtureData.thread>[1]) => (await fixtureData.thread(MAIN_THREAD, request))!;
  const all = mainThread.events;

  it("newest page first, then older ones, without a hole", async () => {
    const newest = await page({ limit: 10 });
    expect(newest.events).toEqual(all.slice(-10));
    expect(newest).toMatchObject({ has_earlier: true, has_more: false });
    const older = await page({ before: newest.events[0]!.id, limit: 500 });
    expect([...older.events, ...newest.events]).toEqual(all);
    expect(older).toMatchObject({ has_earlier: false, has_more: true });
  });
  it("newer ones after a cursor", async () => {
    const seen: number[] = [];
    let after = all[0]!.id;
    for (let more = true; more; ) {
      const next = await page({ after, limit: 7 });
      seen.push(...next.events.map((e) => e.id));
      after = next.next_after;
      more = next.has_more;
    }
    expect(seen).toEqual(all.slice(1).map((e) => e.id));
  });
  it("knows no thread it never heard of", async () => {
    expect(await fixtureData.thread("5", {})).toBeNull();
  });
});

describe("a line under a notice", () => {
  const notice = (kind: string, title: string, detail: string): WaitingItem => ({
    key: kind, kind, repo: "harbor", thread_id: null, title, detail, since: null, back_at: null, target: null, hidden: false,
    actions: [], stamp: null, busy: false, about: [], opens: null, count: 1,
  });

  it("does not say its title again", () => {
    expect(noticeText(notice("deploy", "Deploy", "approve deploy (2 merges)"), 0)).toBe("Approve deploy (2 merges)");
    expect(noticeText(notice("deploy", "Berth calendar", "3 commits"), 0)).toBe("Deploy: 3 commits");
    expect(noticeText(notice("account", "Account", ""), 0)).toBe("Account");
  });

  it("names no button that is only on a card in Discord", () => {
    expect(noticeText(notice("update_ready", "Bot update", "`364be11` is carded, tap Apply update"), 0)).toBe("Ready to install");
    expect(waitingText(notice("resume_parent", "A bell", "a child is waiting, tap Resume parent"), 0)).toBe("The sessions it started are done");
  });

  it("reads as a sentence", () => {
    expect(waitingText(notice("start_pick", "Brass", "Yes, all of it"), 0)).toBe("Start now or later? Yes, all of it");
    expect(waitingText(notice("chain_paused", "Knots", "paused: a step failed"), 0)).toBe("Paused: a step failed");
    expect(waitingText(notice("failed_run", "Knots", "it ran out of memory"), 0)).toBe("Failed: it ran out of memory");
  });
});
