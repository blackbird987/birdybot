import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import type { LiveSession } from "../contract";
import { ANSWER_THREAD } from "../fixtures/families";
import { App } from "./app";
import { findWords } from "./components/landing";
import { type AppData, DataContext } from "./lib/data";
import { homeHref, type Place, threadHref } from "./lib/router";
import { bot, conversation, oldId } from "./test-place";

/*
 * Opening a session at something that was said. As in open.test.tsx a page has a layout
 * here: every message is 500 high, one right after the other, on a screen of 700.
 */
let at = 0;
const parts = () => [...document.querySelectorAll<HTMLElement>("[data-item]")].filter((e) => !e.querySelector("[data-item]"));
const topOf = (e: Element) => Math.max(0, parts().findIndex((part) => e === part || e.contains(part) || part.contains(e))) * 500;
const inSight = () => parts()[Math.round(at / 500)]?.textContent ?? "";
const T = ANSWER_THREAD;

beforeEach(() => {
  at = 0;
  history.replaceState(null, "", "#/");
  vi.spyOn(window, "scrollY", "get").mockImplementation(() => at);
  vi.spyOn(window, "scrollTo").mockImplementation((...to: unknown[]) => void (at = Number(to[1])));
  vi.spyOn(window, "scrollBy").mockImplementation((...to: unknown[]) => void (at += (to[0] as { top: number }).top));
  vi.spyOn(document.documentElement, "scrollHeight", "get").mockImplementation(() => parts().length * 500);
  Element.prototype.scrollIntoView = function (this: Element) {
    at = topOf(this);
  };
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.tagName === "FOOTER") return new DOMRect(0, 700, 0, 100);
    return this.matches("[data-spot], [data-item]") ? new DOMRect(0, topOf(this) - at, 0, 500) : new DOMRect(0, 0, 0, 0);
  });
});
afterEach(() => vi.restoreAllMocks());

const settle = () => act(() => new Promise((done) => setTimeout(done, 20)));
function show(data: AppData) {
  render(
    <DataContext value={data}>
      <App />
    </DataContext>,
  );
}
async function goTo(place: Place | null) {
  window.location.hash = threadHref(T, place);
  await screen.findByRole("heading", { level: 1 });
  await settle();
  await settle();
}
const box = () => screen.queryByRole("textbox", { name: "Message" });
const button = (name: string) => screen.queryByRole("button", { name });
const texts = () => parts().flatMap((part) => /(?:Old|Log) \d+\./.exec(part.textContent)?.[0] ?? []);
async function toTheEnd() {
  for (let n = 0; n < 60 && button("Load newer messages"); n += 1) {
    fireEvent.click(button("Load newer messages")!);
    await settle();
  }
}
/** Asks the bot again, as a page does by itself every few seconds. */
async function next() {
  fireEvent(document, new Event("visibilitychange"));
  await settle();
}

describe("a session opened at something that was said", () => {
  it.each([["in the log", 12, 0], ["from before the log", 0, 14]])("is there, and says that this is not the newest: %s", async (_name, log, old) => {
    const of = conversation(60, 60);
    const { data } = bot(of, { size: 10, page: 10 });
    show(data);
    await goTo(log ? of.event(log) : oldId(old));
    const said = log ? `Log ${log}.` : `Old ${old}.`;
    expect(inSight()).toContain(said);
    expect(document.activeElement!.textContent).toContain(said);
    expect(screen.getByText("You are reading older messages")).toBeTruthy();
    expect(box()).toBeNull();
    // Only the piece: nothing of the newest, and no way to answer in the wrong place.
    expect(texts().length).toBeLessThan(12);
    expect(texts()).not.toContain("Log 60.");
    expect(button("Reply to a part")).toBeNull();
    expect(screen.queryByRole("region", { name: "About this session" })).toBeNull();
  });

  it("leads to the newest, at its ordinary address", async () => {
    const of = conversation(20, 60);
    show(bot(of, { page: 10 }).data);
    await goTo(oldId(5));
    fireEvent.click(button("To the newest")!);
    await waitFor(() => expect(box()).toBeTruthy());
    await settle();
    expect(window.location.hash).toBe(threadHref(T));
    expect(inSight()).toContain("Log 60.");
    expect(document.body.textContent).not.toContain("Old 5.");
  });

  it("becomes the ordinary conversation once it touches the newest, and stands still then", async () => {
    const of = conversation(12, 25);
    show(bot(of, { size: 4, page: 6 }).data);
    await goTo(oldId(8));
    const was = at;
    expect(inSight()).toContain("Old 8.");
    await toTheEnd();
    expect(box()).toBeTruthy();
    expect(at).toBe(was);
    expect(inSight()).toContain("Old 8.");
    expect(window.location.hash).toBe(threadHref(T, oldId(8)));
    while (button("Load older messages")) {
      fireEvent.click(button("Load older messages")!);
      await settle();
    }
    expect(inSight()).toContain("Old 8.");
    for (const fold of screen.queryAllByRole("button", { expanded: false })) if (/Old|Log/.test(fold.textContent)) fireEvent.click(fold);
    await settle();
    expect(texts()).toEqual(of.all());
  });

  it("loads on by itself where the page ends", async () => {
    let near: () => void = () => {};
    vi.stubGlobal("IntersectionObserver", class {
      constructor(come: (entries: { isIntersecting: boolean }[]) => void) {
        near = () => come([{ isIntersecting: true }]);
      }
      observe() {}
      disconnect() {}
    });
    const of = conversation(0, 40);
    show(bot(of, { page: 6 }).data);
    await goTo(of.event(5));
    const had = texts().length;
    act(() => near());
    await settle();
    expect(texts().length).toBeGreaterThan(had);
    vi.unstubAllGlobals();
  });

  it("says so where more can't be read, and tries again when asked", async () => {
    const of = conversation(0, 40);
    const { state, data } = bot(of, { page: 6 });
    show(data);
    await goTo(of.event(5));
    state.down = true;
    fireEvent.click(button("Load newer messages")!);
    await settle();
    expect(screen.getByText("The newer messages can't be read right now.")).toBeTruthy();
    state.down = false;
    const had = texts().length;
    fireEvent.click(button("Try again")!);
    await settle();
    expect(texts().length).toBeGreaterThan(had);
  });

  it("does not look like the present while something runs", async () => {
    const of = conversation(0, 40);
    const { data } = bot(of, { page: 6 });
    const live: LiveSession = {
      instance_id: "t-41", thread_id: T, repo: "", title: "", headline: "Counting pages", activity: "Page 12",
      started_at: 0, context_pct: null, state: "running",
    };
    show({ ...data, thread: async (id, request) => ({ ...(await data.thread(id, request))!, live }) });
    await goTo(of.event(5));
    expect(document.querySelector("header [role=status]")!.textContent).toBe("Running");
    expect(document.body.textContent).not.toContain("Counting pages");
    expect(button("Stop")).toBeNull();
  });

  it("is where you left it when you come back", async () => {
    const of = conversation(0, 60);
    const { state, data } = bot(of, { page: 20 });
    show(data);
    await goTo(of.event(20));
    at = 1500;
    fireEvent.scroll(window);
    const sight = inSight();
    const asked = state.asked.length;
    window.location.hash = homeHref();
    await settle();
    await goTo(of.event(20));
    expect(at).toBe(1500);
    expect(inSight()).toBe(sight);
    expect(state.asked.slice(asked).some((ask) => "thread" in ask && "around" in ask.thread)).toBe(false);
    // The ordinary address is another page.
    await goTo(null);
    expect(inSight()).toContain("Log 60.");
  });

  it("asks for the newest page without it counting as seen, until it is", async () => {
    const of = conversation(0, 30);
    const { state, data } = bot(of, { page: 6 });
    show(data);
    await goTo(of.event(4));
    expect(state.asked.every((ask) => "thread" in ask && ask.thread.apart === true)).toBe(true);
    await toTheEnd();
    state.asked.length = 0;
    await next();
    expect(state.asked).toEqual([{ thread: { limit: 300 } }]);
  });

  it("reads it again when text was taken out of the log since", async () => {
    const of = conversation(0, 40);
    const { state, data } = bot(of, { page: 6 });
    show(data);
    await goTo(of.event(5));
    of.events.find(({ body }) => body === "Log 5.")!.body = "";
    of.r.add(0, "removed", "", { count: 1 } as never, { actor: "system" });
    state.asked.length = 0;
    await next();
    await settle();
    expect(state.asked.filter((ask) => "thread" in ask && "around" in ask.thread)).toHaveLength(1);
    expect(document.body.textContent).not.toContain("Log 5.");
  });
});

describe("a place that can't be opened", () => {
  const newest = () => {
    expect(box()).toBeTruthy();
    expect(inSight()).toContain("Log 30.");
  };
  it("shows the newest with a bot from before this", async () => {
    const of = conversation(10, 30);
    const { state, data } = bot(of, { page: 6 });
    state.knowsPlaces = false;
    show(data);
    await goTo(of.event(4));
    newest();
    expect(screen.getByText("The bot can't open that place yet. This is the newest.")).toBeTruthy();
    fireEvent.click(button("Close this line")!);
    expect(screen.queryByText(/^The bot can't open/)).toBeNull();
  });
  it("shows the newest when it is gone", async () => {
    show(bot(conversation(10, 30), { page: 6 }).data);
    await goTo(oldId(400));
    newest();
    expect(screen.getByText("That message is not there any more. This is the newest.")).toBeTruthy();
  });
  it("can be tried again", async () => {
    const of = conversation(10, 30);
    const { state, data } = bot(of, { page: 6 });
    show({ ...data, older: async (id, request) => (state.down ? Promise.reject(new Error("down")) : data.older(id, request)) });
    state.down = true;
    const { thread } = data;
    data.thread = thread;
    window.location.hash = threadHref(T, oldId(4));
    await settle();
    state.down = false;
    await next();
    await settle();
    await screen.findByText("That place could not be loaded. This is the newest.");
    fireEvent.click(button("Try again")!);
    await settle();
    await settle();
    expect(inSight()).toContain("Old 4.");
    expect(screen.queryByText(/^That place could not/)).toBeNull();
  });
});

describe("what was folded away", () => {
  it.each([
    ["a step", (of: ReturnType<typeof conversation>) => {
      of.r.add(1, "progress", "Thinking", { state: "started" }, { msg: 9801 });
      of.r.add(1, "message", "The inkpot is on page nine", { silent: true });
      of.r.add(1, "progress", "Done", { state: "finished" }, { msg: 9801, run: "t-9" });
    }, "The inkpot is on page nine"],
    ["a prompt", (of: ReturnType<typeof conversation>) =>
      of.r.add(1, "inbound", "First line of it\n\nThe inkpot is on page nine", { prompt: true }, { actor: "system", source: "wake" }), "The inkpot is on page nine"],
  ])("is open: %s", async (_name, add, said) => {
    const of = conversation(0, 9);
    add(of);
    const place = of.events.find(({ body }) => body.includes(said))!.id;
    of.r.add(1, "result", "That was all", { status: "completed", origin: "direct", mode: "build", result_file: null, shape: "inline", meta: {} }, { msg: 9900, run: "t-9" });
    for (let n = 0; n < 40; n += 1) of.says();
    const { data } = bot(of, { page: 12 });
    show(data);
    await goTo(place);
    expect(document.activeElement!.textContent).toContain(said);
  });

  it("marks the message as a whole when no words are known, and that goes away", async () => {
    const of = conversation(0, 40);
    show(bot(of, { page: 6 }).data);
    vi.useFakeTimers({ toFake: ["setTimeout"], shouldAdvanceTime: true });
    await goTo(of.event(5));
    expect(document.querySelector("[data-found]")!.textContent).toContain("Log 5.");
    act(() => void vi.advanceTimersByTime(7000));
    expect(document.querySelector("[data-found]")).toBeNull();
    vi.useRealTimers();
  });
});

describe("the first page from before the log", () => {
  const first = async (olderHere: boolean | undefined, log = 4) => {
    const of = conversation(40, log);
    const { state, data } = bot(of, { size: 10, page: 50 });
    state.olderHere = olderHere;
    show(data);
    await goTo(null);
    return { state, of };
  };
  it("comes by itself when the bot has it, once, and moves nothing", async () => {
    const { state } = await first(true);
    expect(state.asked.filter((ask) => "older" in ask)).toEqual([{ older: {} }]);
    expect(document.body.textContent).toContain("Old 39.");
    expect(inSight()).toContain("Log 4.");
    await next();
    expect(state.asked.filter((ask) => "older" in ask)).toHaveLength(1);
    expect(button("Load older messages")).toBeTruthy();
  });
  it.each([[false], [undefined]])("waits for a tap when it would come from Discord: %s", async (olderHere) => {
    const { state } = await first(olderHere);
    expect(state.asked.some((ask) => "older" in ask)).toBe(false);
    expect(button("Load older messages")).toBeTruthy();
  });
});

describe("the words in what was said", () => {
  const inHtml = (html: string, ...words: string[]) => {
    const root = document.createElement("div");
    root.innerHTML = html;
    return findWords(root, words).map(String);
  };
  it("are found through bold, links and code, and across accents", () => {
    expect(inHtml("<p>The <b>new pl</b>an of <code>één</code> desk</p>", "plan", "een")).toEqual(["plan", "één"]);
  });
  it("are the ones closest together, and not every one there is", () => {
    expect(inHtml("<p>plan. A long way off is a desk of wood.</p><p>The plan of the desk</p><p>And a good while after that there is one more plan</p>", "plan", "desk")).toEqual(["plan", "desk"]);
    const root = document.createElement("div");
    root.innerHTML = "<p>plan. A long way off is a desk of wood.</p><p id=near>The plan of the desk</p>";
    expect(findWords(root, ["plan", "desk"])[0]!.startContainer.parentElement!.id).toBe("near");
  });
  it("are not on a button, and not half in one paragraph and half in the next", () => {
    expect(inHtml("<button>Copy the plan</button><p>pl</p><p>an</p>", "plan")).toEqual([]);
    expect(inHtml("<h2><button>The plan</button></h2>", "plan")).toEqual(["plan"]);
  });
  it("are nothing without words", () => {
    expect(inHtml("<p>The plan</p>")).toEqual([]);
  });
});
