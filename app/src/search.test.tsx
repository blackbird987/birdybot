import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FoundSession, SearchHit, SearchRequest, SearchResponse, SearchState } from "../contract";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { ANSWER_THREAD } from "../fixtures/families";
import { BUSY_REPO, MAIN_THREAD, summaries } from "../fixtures/home";
import { App } from "./app";
import { SEARCH_FIELD } from "./components/search-link";
import { type AppData, DataContext } from "./lib/data";
import { homeHref, repoHref, searchHref, threadHref } from "./lib/router";
import { Refused, Unsendable } from "./lib/refused";
import { joinFound, LOOK } from "./lib/search";
import { bot, conversation, oldId } from "./test-place";
import { computer } from "./test-media";

let at = 0;
beforeEach(() => {
  at = 0;
  vi.useFakeTimers({ shouldAdvanceTime: true });
  history.replaceState(null, "", "#/");
  vi.spyOn(window, "scrollY", "get").mockImplementation(() => at);
  vi.spyOn(window, "scrollTo").mockImplementation((...to: unknown[]) => void (at = Number(to[1])));
  vi.spyOn(document.documentElement, "scrollHeight", "get").mockReturnValue(9000);
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const READY: SearchState = { names_only: false, reading: null, older: "whole", log: true, stopped: false, trouble: false };
const hit = (place: string, text = "The maple desk", more: Partial<SearchHit> = {}): SearchHit =>
  ({ place, at: NOW - 86_400, from: "session", line: [{ text: "Here is " }, { text, marked: true }], ...more });
const session = (thread: string, hits: SearchHit[], more = false, title = `Session ${thread}`): FoundSession =>
  ({ thread, title, repo: BUSY_REPO, state: "resting", hits, more });
const answer = (found: FoundSession[], more: Partial<SearchResponse> = {}, state: Partial<SearchState> = {}): SearchResponse =>
  ({ sessions: [], more_sessions: false, projects: [], found, cursor: null, ...more, state: { ...READY, ...state } });

type Says = (request: SearchRequest) => SearchResponse | Promise<SearchResponse>;
/** A bot of which a test says what it finds. `asked`: the questions with words. */
function searching(says: Says, over: Partial<AppData> = {}) {
  const asked: SearchRequest[] = [];
  const state = { says, looks: 0, idle: READY };
  const data: AppData = {
    ...fixtureData,
    ...over,
    search: async (request) => {
      if (request.words === "") {
        state.looks += 1;
        return answer([], {}, state.idle);
      }
      asked.push(request);
      return state.says(request);
    },
  };
  return { asked, state, data };
}

const pass = (ms = 30) => act(() => vi.advanceTimersByTimeAsync(ms));
const field = () => screen.getByRole<HTMLInputElement>("searchbox", { name: "Search" });
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const press = async (name: string | RegExp) => {
  fireEvent.click(button(name));
  await pass();
};
const type = (words: string) => fireEvent.change(field(), { target: { value: words } });
const ask = async (words: string) => {
  type(words);
  await pass(300);
};
const said = () => within(screen.getByRole("main")).getByRole("status").textContent;
const pageText = () => screen.getByRole("main").textContent!;
async function open(data: AppData = fixtureData, hash = searchHref()) {
  history.replaceState(null, "", hash);
  render(
    <DataContext value={data}>
      <App />
    </DataContext>,
  );
  await pass();
}
const go = async (hash: string) => {
  window.location.hash = hash;
  await pass(60);
};
const goBack = async () => {
  history.back();
  await pass(100);
};
const wait = <T,>() => {
  let done!: (value: T) => void;
  let fail!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => [done, fail] = [yes, no]);
  return { promise, done, fail };
};

describe("asking", () => {
  it("has the keyboard, and asks once after a short pause", async () => {
    const { asked, data } = searching(() => answer([session("1", [hit("5")])]));
    await open(data);
    expect(document.activeElement).toBe(field());
    type("ma");
    await pass(100);
    type("maple");
    await pass(100);
    expect(asked).toEqual([]);
    await pass(200);
    expect(asked).toEqual([{ words: "maple" }]);
    expect(screen.getByRole("heading", { name: /^Session 1/ })).toBeTruthy();
    expect(window.location.hash).toBe("#/search");
  });

  it("asks at once with Enter, and not again what is there already", async () => {
    const { asked, data } = searching(() => answer([]));
    await open(data);
    type("maple");
    fireEvent.submit(screen.getByRole("search"));
    await pass();
    expect(asked).toHaveLength(1);
    await pass(400);
    type("maple ");
    await pass(400);
    fireEvent.submit(screen.getByRole("search"));
    await pass();
    expect(asked).toHaveLength(1);
  });

  it("never shows an older answer over a newer one", async () => {
    const [first, second] = [wait<SearchResponse>(), wait<SearchResponse>()];
    const { data } = searching(({ words }) => (words === "map" ? first : second).promise);
    await open(data);
    await ask("map");
    await ask("maple");
    second.done(answer([session("2", [hit("6")])]));
    await pass();
    first.done(answer([session("1", [hit("5")])]));
    await pass();
    expect(screen.queryByText("Session 1")).toBeNull();
    expect(screen.getByText("Session 2")).toBeTruthy();
  });

  it("forgets a question when the field is cleared, and keeps the keyboard", async () => {
    const late = wait<SearchResponse>();
    const { data } = searching(() => late.promise);
    await open(data);
    await ask("maple");
    fireEvent.click(button("Clear"));
    late.done(answer([session("1", [hit("5")])]));
    await pass();
    expect(field().value).toBe("");
    expect(document.activeElement).toBe(field());
    expect(screen.queryByText("Session 1")).toBeNull();
    expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
  });

  it("asks again when another tab of this device was in between, and not for ever", async () => {
    const stale = () => Promise.reject(new Refused(409, "stale", "A newer question came.", null));
    let left = 2;
    const { asked, state, data } = searching(() => (left-- > 0 ? stale() : answer([session("1", [hit("5")])])));
    await open(data);
    await ask("maple");
    await pass(1500);
    expect(asked).toHaveLength(3);
    expect(screen.getByText("Session 1")).toBeTruthy();
    state.says = stale;
    await ask("desk");
    await pass(5000);
    expect(asked).toHaveLength(7);
    expect(button("Try again")).toBeTruthy();
  });

  it("asks in one project or only for your own words, and widens in one tap", async () => {
    const { asked, data } = searching(() => answer([]));
    await open(data, searchHref(BUSY_REPO));
    await ask("maple");
    await press("My words");
    expect(asked).toEqual([{ words: "maple", project: BUSY_REPO }, { words: "maple", mine: true, project: BUSY_REPO }]);
    expect(pageText()).toContain(`Nothing found in what you said in ${BUSY_REPO}`);
    await press("Search everything");
    expect(asked.at(-1)).toEqual({ words: "maple" });
    expect(window.location.hash).toBe("#/search");
    await press("My words");
    await press(/^One project/);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: new RegExp(BUSY_REPO) }));
    await pass(400);
    expect(asked.at(-1)).toEqual({ words: "maple", mine: true, project: BUSY_REPO });
    expect(window.location.hash).toBe(searchHref(BUSY_REPO));
    await press(new RegExp(`^${BUSY_REPO}`));
    expect(asked.at(-1)).toEqual({ words: "maple", mine: true });
    await press("Everything");
    expect(asked.at(-1)).toEqual({ words: "maple" });
  });
});

describe("what was found", () => {
  it("names who said it, marks the words, and opens there with the words in memory only", async () => {
    const hits = [hit("55", "maple"), hit("old-900000000000007005", "maple", { from: "owner" }), hit("54", "maple", { from: "guest" })];
    const { data } = searching(() => answer([session(MAIN_THREAD, hits)]));
    await open(data);
    await ask("maple");
    const links = within(screen.getByRole("main")).getAllByRole("link").map((link) => link.getAttribute("href"));
    expect(links).toEqual(expect.arrayContaining([threadHref(MAIN_THREAD, 55), threadHref(MAIN_THREAD, "900000000000007005"), threadHref(MAIN_THREAD, 54)]));
    expect(pageText()).toContain("You: Here is maple");
    expect(pageText()).toContain("Guest: Here is maple");
    expect([...document.querySelectorAll("mark")].map((mark) => mark.textContent)).toEqual(["maple", "maple", "maple"]);
    expect(links.join()).not.toContain("maple");
  });

  it("puts names above it: three, and then all of them", async () => {
    const sessions = summaries.slice(0, 5);
    const { data } = searching(() => answer([], { sessions, more_sessions: true, projects: [BUSY_REPO] }));
    await open(data);
    await ask("e");
    const names = () => within(screen.getByRole("region", { name: "Sessions" })).getAllByRole("link");
    expect(names()).toHaveLength(3);
    expect(within(screen.getByRole("region", { name: "Projects" })).getByRole("link").getAttribute("href")).toBe(repoHref(BUSY_REPO));
    await press("All 5 and more");
    expect(names()).toHaveLength(5);
    expect(pageText()).toContain("There are more.");
  });

  it("puts pages together by session, each message once, and says it once to a screen reader", async () => {
    const { asked, data } = searching(({ cursor }) =>
      cursor ? answer([session("1", [hit("5"), hit("4")]), session("2", [hit("3")])]) : answer([session("1", [hit("6"), hit("5")])], { cursor: "next" }));
    await open(data);
    await ask("maple");
    expect(said()).toBe("Found 1 session with these words in it");
    await press("Show more");
    expect(asked[1]).toEqual({ words: "maple", cursor: "next" });
    expect(screen.getAllByText("Session 1")).toHaveLength(1);
    const places = within(screen.getByRole("main")).getAllByRole("link").map((link) => /at=(\d+)/.exec(link.getAttribute("href")!)?.[1]).filter(Boolean);
    expect(places).toEqual(["6", "5", "4", "3"]);
    expect(said()).toBe("Found 2 sessions with these words in them");
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("has more of one session under it, page after page", async () => {
    const { asked, data } = searching(({ thread, cursor }) => {
      if (!thread) return answer([session("1", [hit("9")], true), session("2", [hit("8")])]);
      return cursor ? answer([session("1", [hit("5")])]) : answer([session("1", [hit("9"), hit("7")])], { cursor: "deeper" });
    });
    await open(data);
    await ask("maple");
    await press("More in this session");
    await press("More in this session");
    expect(asked.slice(1)).toEqual([{ words: "maple", thread: "1" }, { words: "maple", thread: "1", cursor: "deeper" }]);
    expect(screen.queryByRole("button", { name: "More in this session" })).toBeNull();
    const places = within(screen.getByRole("main")).getAllByRole("link").map((link) => /at=(\d+)/.exec(link.getAttribute("href")!)?.[1]).filter(Boolean);
    expect(places).toEqual(["9", "7", "5", "8"]);
  });

  it("says no where the tap was, and keeps what was there", async () => {
    const no = () => Promise.reject(new Error("down"));
    const { data } = searching(({ cursor, thread }) => (cursor || thread ? no() : answer([session("1", [hit("9")], true)], { cursor: "next" })));
    await open(data);
    await ask("maple");
    for (const name of ["More in this session", "Show more"]) {
      await press(name);
      const alert = screen.getByRole("alert");
      expect(button(name).compareDocumentPosition(alert) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(screen.getByText("Session 1")).toBeTruthy();
    }
  });

  it("comes back as it was, at the same place, and asks nothing", async () => {
    const { asked, data } = searching(({ cursor }) =>
      cursor ? answer([session("2", [hit("3")])]) : answer([session(MAIN_THREAD, [hit("55")], false, "The long one")], { cursor: "next" }));
    await open(data);
    await ask("maple");
    await press("My words");
    await press("Show more");
    at = 640;
    fireEvent.scroll(window);
    fireEvent.click(screen.getByRole("link", { name: /The long one/ }));
    await pass(200);
    expect(window.location.hash).toBe(threadHref(MAIN_THREAD, 55));
    const before = asked.length;
    await goBack();
    expect(field().value).toBe("maple");
    expect(button("My words").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("Session 2")).toBeTruthy();
    expect(at).toBe(640);
    expect(document.activeElement).not.toBe(field());
    await pass(400);
    expect(asked).toHaveLength(before);
  });

  it("starts at the top with other words", async () => {
    const { data } = searching(() => answer([session("1", [hit("5")])]));
    await open(data);
    await ask("maple");
    at = 640;
    await ask("desk");
    expect(at).toBe(0);
  });
});

describe("what it says when there is less", () => {
  it.each([
    ["nothing", answer([]), "Nothing found"],
    ["only short words", answer([], {}, { names_only: true }), "Only names were searched."],
    ["stopped on time", answer([], { cursor: "next" }, { stopped: true }), "the bot stopped for a moment"],
    ["the log can't be read", answer([], {}, { log: false }), "can\u2019t read what it recorded"],
    ["no copy", answer([], {}, { older: "missing" }), "the bot has no copy of them"],
    ["part of the copy", answer([], {}, { older: "partly" }), "are not copied yet"],
    ["trouble", answer([], {}, { trouble: true }), "Something is wrong with the search on the PC"],
  ])("%s", async (_name, response, text) => {
    const { data } = searching(() => response);
    await open(data);
    await ask("maple");
    expect(pageText()).toContain(text);
    expect(said()).toBe("Nothing found");
  });

  it.each([
    ["an older bot", new Refused(405, null, null, null), "This bot can\u2019t search yet."],
    ["a search that is out", new Refused(503, "unavailable", "This bot can't search.", null), "This bot can't search."],
    ["no way to send it", new Unsendable("Too long."), "Too long."],
  ])("%s: %s", async (_name, error, text) => {
    const { asked, state, data } = searching(() => answer([session("1", [hit("5")])]));
    await open(data);
    await ask("maple");
    state.says = () => Promise.reject(error);
    await ask("desk");
    expect(screen.getByRole("alert").textContent).toContain(text);
    expect(screen.queryByText("Session 1")).toBeNull();
    state.says = () => answer([session("2", [hit("5")])]);
    await press("Try again");
    expect(asked.at(-1)).toEqual({ words: "desk" });
    expect(screen.getByText("Session 2")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says before a word is typed that an older bot can't search", async () => {
    await open({ ...fixtureData, search: () => Promise.reject(new Refused(404, "not_found", null, null)) });
    expect(screen.getByRole("alert").textContent).toContain("This bot can\u2019t search yet.");
  });

  it("follows how far the bot is with reading, and offers to search again when all is in", async () => {
    const { asked, state, data } = searching(() => answer([], {}, { reading: 40 }));
    state.idle = { ...READY, reading: 40 };
    await open(data);
    expect(pageText()).toContain("40% is in");
    await ask("maple");
    state.idle = { ...READY, reading: 70 };
    await pass(LOOK + 50);
    expect(pageText()).toContain("70% is in");
    state.idle = READY;
    await pass(LOOK + 50);
    expect(pageText()).toContain("Everything is in now.");
    const { looks } = state;
    await pass(LOOK * 3);
    expect(state.looks).toBe(looks);
    state.says = () => answer([session("1", [hit("5")])]);
    await press("Search again");
    expect(asked).toHaveLength(2);
    expect(pageText()).not.toContain("Everything is in now.");
  });
});

describe("the way there", () => {
  it("is on Home, with a new page every time, that has what was opened last", async () => {
    const { data } = searching(() => answer([]));
    await open(data, threadHref(MAIN_THREAD));
    const title = summaries.find(({ id }) => id === MAIN_THREAD)!.title;
    await go(homeHref());
    fireEvent.click(screen.getByRole("link", { name: "Search" }));
    // The keyboard of a phone only comes for a field that gets it in the tap.
    expect(document.activeElement!.tagName).toBe("INPUT");
    fireEvent.change(document.activeElement!, { target: { value: "ma" } });
    await pass(60);
    expect(document.activeElement).toBe(field());
    expect(field().value).toBe("ma");
    expect(document.querySelectorAll("input")).toHaveLength(1);
    await go(homeHref());
    fireEvent.click(screen.getByRole("link", { name: "Search" }));
    await pass(60);
    expect(field().value).toBe("");
    expect(within(screen.getByRole("region", { name: "Opened last" })).getByRole("link", { name: title }).getAttribute("href")).toBe(threadHref(MAIN_THREAD));
  });

  it("is on the page of a project, for that project", async () => {
    await open(fixtureData, repoHref(BUSY_REPO));
    fireEvent.click(screen.getByRole("link", { name: "Search in this project" }));
    await pass(60);
    expect(button(new RegExp(`^${BUSY_REPO}`)).getAttribute("aria-pressed")).toBe("true");
  });

  it("is a key on a computer, but not while you type or are asked something", async () => {
    computer();
    await open(fixtureData, threadHref(MAIN_THREAD));
    const box = screen.getByRole("textbox", { name: "Message" });
    fireEvent.keyDown(box, { key: "/" });
    fireEvent.keyDown(box, { key: "k", ctrlKey: true });
    const dialog = document.createElement("dialog");
    dialog.setAttribute("open", "");
    document.body.append(dialog);
    fireEvent.keyDown(document.body, { key: "/" });
    dialog.remove();
    fireEvent.keyDown(document.body, { key: "k" });
    await pass(60);
    expect(window.location.hash).toBe(threadHref(MAIN_THREAD));
    expect(fireEvent.keyDown(document.body, { key: "/" })).toBe(false);
    await pass(60);
    expect(window.location.hash).toBe("#/search");
    fireEvent.change(field(), { target: { value: "maple" } });
    field().blur();
    fireEvent.keyDown(document.body, { key: "K", ctrlKey: true });
    expect(document.activeElement!.id).toBe(SEARCH_FIELD);
    expect(field().value).toBe("maple");
  });

  it("has no key on a phone", async () => {
    await open(fixtureData, homeHref());
    fireEvent.keyDown(document.body, { key: "/" });
    await pass(60);
    expect(window.location.hash).toBe(homeHref());
  });
});

it("finds something in the sample data", async () => {
  await open();
  const word = /[a-z]{5,}/i.exec(summaries.map(({ title }) => title).join(" "))![0];
  await ask(word.toUpperCase());
  expect(within(screen.getByRole("region", { name: "Sessions" })).getAllByRole("link").length).toBeGreaterThan(0);
});

it("keeps a session where it is when a later page has more of it", () => {
  const joined = joinFound([session("1", [hit("9")]), session("2", [hit("8")])], [session("2", [hit("8"), hit("7")], true), session("3", [hit("6")])]);
  expect(joined.map(({ thread, hits, more }) => [thread, hits.map(({ place }) => place), more])).toEqual([
    ["1", ["9"], false], ["2", ["8", "7"], true], ["3", ["6"], false],
  ]);
});

describe("a found message, opened", () => {
  const long = `The numbers fit.\n\n## What I counted\n\n${"Every page has its own number here. ".repeat(30)}\n\n## What is left\n\n${"The maple desk is not in the list. ".repeat(30)}`;
  it("is a part of a long answer that was folded, with the words marked", async () => {
    const marks = new Map<string, { ranges: Range[] }>();
    vi.stubGlobal("Highlight", class {
      ranges: Range[];
      constructor(...ranges: Range[]) {
        this.ranges = ranges;
      }
    });
    vi.stubGlobal("CSS", { ...globalThis.CSS, highlights: marks });
    const of = conversation(4, 9);
    of.r.add(1, "result", long, { status: "completed", origin: "direct", mode: "build", result_file: null, shape: "folds", meta: {} } as never, { msg: 9900 });
    const place = of.events.at(-1)!.id;
    for (let n = 0; n < 40; n += 1) of.says();
    const { thread, older } = bot(of, { page: 12 }).data;
    const { data } = searching(() => answer([session(ANSWER_THREAD, [hit(String(place)), hit(`old-${oldId(2)}`)])]), { thread, older });
    await open(data);
    await ask("maple desk");
    fireEvent.click(screen.getByRole("link", { name: /Session/ }));
    await waitFor(() => expect(marks.get("found")).toBeTruthy());
    const { ranges } = marks.get("found")!;
    expect(ranges.map(String)).toEqual(["maple", "desk"]);
    expect(ranges[0]!.startContainer.parentElement!.closest("[hidden]")).toBeNull();
    cleanup();
    expect(marks.size).toBe(0);
    vi.unstubAllGlobals();
  });
});
