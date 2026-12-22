import { afterEach, describe, expect, it, vi } from "vitest";
import { choices, NOW, recorder } from "../../fixtures/build";
import { fixtureData } from "../../fixtures/client";
import { busyHome, MAIN_THREAD } from "../../fixtures/home";
import { mainThread } from "../../fixtures/main-thread";
import { copyText } from "./copy";
import { openPoints, threadFacts } from "./facts";
import { foldThread } from "./fold";
import { ago, bytes, duration, headline, shortAgo } from "./format";
import { safeUrl } from "./links";
import { homeHref, parseRoute, threadHref } from "./router";
import { groupWaiting, sortWaiting, WAITING_KINDS, waitingLabel } from "./waiting";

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

it("only opens http, https and discord addresses", () => {
  expect(safeUrl("https://example.com/a?b=1")).toBe("https://example.com/a?b=1");
  expect(safeUrl("discord://discord.com/channels/1")).not.toBeNull();
  for (const bad of ["javascript:alert(1)", " JavaScript:alert(1)", "java\nscript:alert(1)", "data:text/html,x", "file:///x", "/x", "x", "", undefined, 3]) {
    expect(safeUrl(bad), String(bad)).toBeNull();
  }
});

it("routes there and back", () => {
  expect(parseRoute("")).toEqual({ page: "picker" });
  expect(parseRoute("#/")).toEqual({ page: "picker" });
  expect(parseRoute(homeHref("dense"))).toEqual({ page: "home", look: "dense", sample: "busy" });
  expect(parseRoute(homeHref("dense", "empty"))).toMatchObject({ sample: "empty" });
  expect(parseRoute(threadHref("dashboard", "12"))).toEqual({ page: "thread", look: "dashboard", id: "12" });
  for (const bad of ["#/nope/home", "#/dense", "#/dense/thread", "#/dense/thread/x", "#/dense/thread/1/2", "#/dense/home/1"]) {
    expect(parseRoute(bad), bad).toEqual({ page: "unknown" });
  }
});

it("writes times, lengths and sizes", () => {
  expect([10, 300, 3 * 3600, 2 * 86_400, 21 * 86_400].map((s) => shortAgo(NOW - s, NOW))).toEqual(["now", "5m", "3h", "2d", "3w"]);
  expect(ago(NOW + 7200, NOW)).toBe("in 2h");
  expect(ago(NOW, NOW)).toBe("just now");
  expect([45, 725, 7800, -3].map(duration)).toEqual(["45s", "12m 05s", "2h 10m", "0s"]);
  expect([500, 2048, 3 * 1024 * 1024].map(bytes)).toEqual(["500 B", "2 KB", "3.0 MB"]);
});

it("finds the line that says something", () => {
  expect(headline("```\ncode\n```\n\n---\n## **Done:** see [the log](https://x.y)\nmore")).toBe("Done: see the log");
  expect(headline("")).toBe("");
});

describe("waiting items", () => {
  it("sorts by kind, then the longest wait, and unknown kinds last", () => {
    const sorted = sortWaiting(busyHome.waiting);
    expect(sorted).toHaveLength(40);
    expect(sorted.at(-1)!.kind in WAITING_KINDS).toBe(false);
    const groups = groupWaiting(busyHome.waiting);
    expect(groups.flatMap((g) => g.items)).toEqual(sorted);
    const known = Object.keys(WAITING_KINDS);
    const ranks = groups.slice(0, -1).map((g) => known.indexOf(g.kind));
    expect(ranks).toEqual(ranks.toSorted((a, b) => a - b));
  });
  it("names a kind it does not know", () => {
    expect(waitingLabel("calendar_conflict").label).toBe("Calendar conflict");
    expect(waitingLabel("toString").label).toBe("ToString");
  });
});

describe("facts of a thread", () => {
  it("adds up the answers", () => {
    const facts = threadFacts(foldThread(mainThread.events));
    expect(facts.cost).toBeCloseTo(10.1435);
    expect(facts.branch).toBe("work/t-902");
    expect(facts.open).toEqual([]);
  });
  it("lists what is open, without what only changes the view", () => {
    const r = recorder("1", 1);
    r.add(3, "result", "Which one?", { buttons: [choices("q-1", "A", "B"), [{ label: "Mode", data: "mode:q-1" }]] }, { msg: 1 });
    r.add(2, "message", "**Held.** Look first.", { buttons: [[{ label: "Merge", data: "merge:1" }, { label: "Discard", data: "discard:1" }]] }, { msg: 2 });
    expect(openPoints(foldThread(r.events))).toEqual(["Pick one: A, B", "Merge or Discard: Held. Look first."]);
  });
  it("knows no cost when nobody named one", () => {
    expect(threadFacts([])).toEqual({ headline: null, cost: null, branch: null, open: [] });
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
