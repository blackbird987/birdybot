import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LiveSession, OlderRequest, OlderResponse, ThreadEvent } from "../contract";
import { choices, recorder } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { ANSWER_THREAD } from "../fixtures/families";
import { OLD_THREAD } from "../fixtures/home";
import { App } from "./app";
import { type AppData, DataContext } from "./lib/data";
import { homeHref, threadHref } from "./lib/router";
import { media } from "./test-media";

/*
 * Where a session opens. A test has no layout of its own, so this gives it one:
 * every part that can be gone to is 500 high and starts 1000 after the one
 * before it, on a screen of 700. So one of them is in sight at a time.
 */
let at = 0;
let smooth = false;
const spots = () =>
  [...document.querySelectorAll<HTMLElement>("[data-spot]")].filter((e) => !e.querySelector("[data-spot]") && e.tagName !== "H2");
const topOf = (e: Element) => spots().findIndex((spot) => e === spot || e.contains(spot)) * 1000;
const inSight = () => spots()[Math.round(at / 1000)]?.textContent ?? "";
const scrollTo = (y: number) => {
  at = y;
  fireEvent.scroll(window);
};

beforeEach(() => {
  at = 0;
  smooth = false;
  history.replaceState(null, "", "#/");
  vi.spyOn(window, "scrollY", "get").mockImplementation(() => at);
  vi.spyOn(window, "scrollTo").mockImplementation((...to: unknown[]) => void (at = Number(to[1])));
  Element.prototype.scrollIntoView = function (this: Element, how) {
    smooth = typeof how === "object" && how.behavior === "smooth";
    at = topOf(this);
  };
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.tagName === "FOOTER") return new DOMRect(0, 700, 0, 100);
    return this.matches("[data-spot]") ? new DOMRect(0, topOf(this) - at, 0, 500) : new DOMRect(0, 0, 0, 0);
  });
});
afterEach(() => vi.restoreAllMocks());

const LONG = "Read every page of the booklet and compare the numbers. ".repeat(60);
const RUN = "t-41";

/** A session that grows during a test. */
function session() {
  const r = recorder(ANSWER_THREAD, 50_000);
  const result = { status: "completed", origin: "direct", mode: "build", result_file: null, shape: "inline", meta: {} } as const;
  let n = 0;
  return {
    events: () => [...r.events],
    asks: (text: string) => r.add(90, "inbound", text, {}, { actor: "owner", source: "user_message" }),
    prompts: (text: string) => r.add(90, "inbound", text, { prompt: true }, { actor: "system", source: "wake" }),
    starts: () => r.add(80, "progress", "Thinking", { state: "started" }, { msg: 5000 + ++n }),
    step: (text: string) => r.add(70, "message", text, { silent: true }),
    answers(text: string, ...labels: string[]) {
      r.add(60, "progress", "Done", { state: "finished" }, { msg: 5000 + n, run: RUN });
      const msg = 6000 + r.events.length;
      r.add(60, "result", text, labels.length > 0 ? { ...result, buttons: [choices(RUN, ...labels)] } : result, { msg, run: RUN });
      return msg;
    },
    fails: () => r.add(60, "progress", "Failed", { state: "failed" }, { msg: 5000 + n, run: RUN }),
    edits: (msg: number, text: string) => r.add(50, "edit", text, {}, { msg, run: RUN }),
  };
}
type Session = ReturnType<typeof session>;

const running: LiveSession = {
  instance_id: RUN, thread_id: ANSWER_THREAD, repo: "", title: "", headline: "Counting pages", activity: "Page 12",
  started_at: 0, context_pct: null, state: "running",
};

/** The app with this session in it. What the bot answers can be held back, or fail. */
function start(of: Session) {
  const state = { live: null as LiveSession | null, wait: Promise.resolve() as Promise<unknown> };
  const data: AppData = {
    ...fixtureData,
    every: { page: 1e6, thread: 1e6 },
    async thread(id, request) {
      const events: ThreadEvent[] = of.events();
      const { live } = state;
      await state.wait;
      return { ...(await fixtureData.thread(id, request))!, events, live };
    },
  };
  render(
    <DataContext value={data}>
      <App />
    </DataContext>,
  );
  return state;
}

const settle = () => act(() => new Promise((done) => setTimeout(done, 20)));
async function enter() {
  window.location.hash = threadHref(ANSWER_THREAD);
  await screen.findByRole("textbox", { name: "Message" });
  await settle();
}
async function leave() {
  window.location.hash = homeHref();
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull());
  await settle();
}
/** Asks the bot again, as a page does by itself every few seconds. */
async function next() {
  window.dispatchEvent(new Event("online"));
  await settle();
}
const button = () => screen.queryByRole("button", { name: "To the newest" });

describe("a session opens", () => {
  it("at the start of its last answer, and not at the long prompt before it", async () => {
    const it = session();
    it.asks("Is the booklet ready?");
    it.starts();
    it.answers("The first answer");
    it.prompts(LONG);
    it.starts();
    it.step("Read the layout");
    it.answers("The last answer");
    start(it);
    await enter();
    expect(inSight()).toContain("The last answer");
    expect(smooth).toBe(false);
    expect(button()).toBeNull();
  });

  it("at what waits for the owner, when there is something after it too", async () => {
    const it = session();
    it.asks("Which paper?");
    it.starts();
    it.answers("Which one do you want?", "Thin", "Thick");
    it.answers("By the way, the printer is back");
    start(it);
    await enter();
    expect(inSight()).toContain("Which one do you want?");
  });

  it("at what goes on, as long as there is no answer yet", async () => {
    const it = session();
    it.asks("Is the booklet ready?");
    it.starts();
    it.answers("The first answer");
    it.prompts(LONG);
    it.starts();
    it.step("Read the layout");
    start(it).live = running;
    await enter();
    expect(inSight()).toContain("Counting pages");
  });

  it("at its last question when nothing came of it, and at the top when that is all there is", async () => {
    const it = session();
    it.asks("Is the booklet ready?");
    start(it);
    await enter();
    expect(at).toBe(0);
    await leave();
    it.starts();
    it.answers("Yes");
    it.asks("And the cover?");
    await enter();
    expect(inSight()).toContain("Yes");
  });
});

describe("a session you were in before", () => {
  /** Two answers, and you left it while reading the first one. */
  async function leftHalfway() {
    const it = session();
    it.asks("Is the booklet ready?");
    it.starts();
    const first = it.answers("The first answer");
    it.asks("And the cover?");
    it.starts();
    it.answers("The second answer");
    const state = start(it);
    await enter();
    fireEvent.click(screen.getByRole("button", { name: /Is the booklet ready/ }));
    const old = spots().findIndex((spot) => spot.textContent?.includes("The first answer"));
    scrollTo(old * 1000 + 30);
    await leave();
    return { it, state, first, old: old * 1000 + 30 };
  }
  /** Comes back while the bot takes its time, so what is there is from memory. */
  async function comeBack(state: { wait: Promise<unknown> }) {
    let answer = () => {};
    let fail = () => {};
    state.wait = new Promise<void>((done, no) => {
      answer = done;
      fail = () => no(new Error("no connection"));
    });
    await enter();
    return {
      answer: async () => (answer(), await settle()),
      fail: async () => (fail(), await settle()),
    };
  }

  it("is where it was, and goes to a new answer once the bot has told of it", async () => {
    const { it, state, old } = await leftHalfway();
    it.prompts(LONG);
    it.starts();
    it.answers("The third answer");
    const bot = await comeBack(state);
    expect(at).toBe(old);
    expect(inSight()).toContain("The first answer");
    await bot.answer();
    expect(inSight()).toContain("The third answer");
    expect(smooth).toBe(false);
    // Only that once: the one after it is for the button.
    const there = at;
    state.wait = Promise.resolve();
    it.asks("Thanks. Print it.");
    it.starts();
    it.answers("The fourth answer");
    await next();
    expect(at).toBe(there);
    fireEvent.click(button()!);
    expect(inSight()).toContain("The fourth answer");
    expect(smooth).toBe(true);
    expect(document.activeElement?.textContent).toContain("The fourth answer");
    fireEvent.scroll(window);
    expect(button()).toBeNull();
  });

  it("stays where it was when nothing new came in", async () => {
    const { state, old } = await leftHalfway();
    const bot = await comeBack(state);
    await bot.answer();
    expect(at).toBe(old);
    expect(button()).not.toBeNull();
  });

  it("stays where it was for new steps, or a change to an old answer", async () => {
    const { it, state, first, old } = await leftHalfway();
    it.edits(first, "The first answer, corrected");
    it.starts();
    it.step("Read the layout");
    state.live = running;
    const bot = await comeBack(state);
    await bot.answer();
    expect(inSight()).toContain("corrected");
    expect(at).toBe(old);
  });

  it.each([
    ["scrolled", () => scrollTo(at + 40)],
    ["tapped", () => fireEvent.pointerDown(document.body)],
    ["typed", () => fireEvent.input(screen.getByRole("textbox", { name: "Message" }), { target: { value: "Wait" } })],
  ])("stays when you %s before the bot answered, and the button leads on", async (_, touch) => {
    const { it, state } = await leftHalfway();
    it.asks("Thanks. Print it.");
    it.starts();
    it.answers("The third answer");
    const bot = await comeBack(state);
    touch();
    const there = at;
    await bot.answer();
    expect(at).toBe(there);
    fireEvent.click(button()!);
    expect(inSight()).toContain("The third answer");
  });

  it("stays when the first question fails, also when a later one works", async () => {
    const { it, state, old } = await leftHalfway();
    it.asks("Thanks. Print it.");
    it.starts();
    it.answers("The third answer");
    const bot = await comeBack(state);
    await bot.fail();
    expect(screen.getByText(/^This is from earlier/)).toBeTruthy();
    expect(at).toBe(old);
    state.wait = Promise.resolve();
    await next();
    expect(at).toBe(old);
    expect(button()).not.toBeNull();
  });

  it("goes to an answer that came in out of sight while it was open", async () => {
    const { it, state } = await leftHalfway();
    state.wait = Promise.resolve();
    await enter();
    it.asks("Thanks. Print it.");
    it.starts();
    it.answers("The third answer");
    const there = at;
    await next();
    expect(at).toBe(there);
    await leave();
    // Not on what it still had from then alone.
    await (await comeBack(state)).fail();
    expect(at).toBe(there);
    await leave();
    state.wait = Promise.resolve();
    await enter();
    expect(inSight()).toContain("The third answer");
  });
});

describe("what is in the way", () => {
  const steps = () => screen.getByRole("region", { name: "Steps" });
  const isOpen = (part: HTMLElement) => part.querySelector("button")!.getAttribute("aria-expanded") === "true";

  it("is one line for a prompt that no person wrote, and never for what somebody said", async () => {
    const it = session();
    it.asks(LONG);
    it.prompts("**Wake up**\n\nThe rest of a long prompt");
    start(it);
    await enter();
    const prompt = screen.getByRole("region", { name: "Automated prompt" });
    expect(isOpen(prompt)).toBe(false);
    expect(prompt.textContent).toBe("Wake-upWake up");
    fireEvent.click(prompt.querySelector("button")!);
    expect(prompt.textContent).toContain("The rest of a long prompt");
    // Yours is an earlier turn here, and whole once that is open.
    fireEvent.click(screen.getByRole("button", { name: /Read every page/ }));
    expect(screen.getAllByText((_, e) => e?.tagName === "P" && e.textContent === LONG.trim())).toHaveLength(1);
  });

  it("is the steps of a run that is over, and not of one that goes on or failed", async () => {
    const it = session();
    it.asks("Is the booklet ready?");
    it.starts();
    it.step("Read the layout");
    const state = start(it);
    state.live = running;
    await enter();
    expect(steps().textContent).toContain("Read the layout");
    // It ends while you read it, and nothing moves. Also not after you were gone.
    it.answers("The first answer");
    state.live = null;
    await next();
    expect(screen.getByText("The first answer")).toBeTruthy();
    expect(isOpen(steps())).toBe(true);
    await leave();
    await enter();
    expect(isOpen(steps())).toBe(true);
    cleanup();
    // Coming in when it is over already.
    start(it);
    await enter();
    expect(isOpen(steps())).toBe(false);
    cleanup();
    const failing = session();
    failing.asks("Is the booklet ready?");
    failing.starts();
    failing.step("Read the layout");
    failing.fails();
    start(failing);
    await enter();
    expect(isOpen(steps())).toBe(true);
  });
});

it("does not glide when less motion is asked for", async () => {
  const r = session();
  r.asks("Is the booklet ready?");
  r.starts();
  r.answers("Yes");
  start(r);
  await enter();
  scrollTo(5000);
  media((query) => query.includes("reduce"));
  fireEvent.click(button()!);
  expect(inSight()).toContain("Yes");
  expect(smooth).toBe(false);
});

describe("what goes on now, while you read back", () => {
  const line = () => screen.queryByRole("button", { name: /Counting pages/ });
  async function working() {
    const r = session();
    r.asks("Is the booklet ready?");
    r.starts();
    r.answers("Yes");
    r.asks("Count the pages too");
    r.starts();
    const bot = start(r);
    bot.live = { ...running, started_at: fixtureData.now() - 12 * 60 };
    await enter();
    return bot;
  }

  it("hangs from the bar with its time, and is gone at the thing itself", async () => {
    await working();
    expect(inSight()).toContain("Page 12");
    expect(line()).toBeNull();
    scrollTo(5000);
    expect(line()!.textContent).toBe("Counting pagesPage 1212 min");
    expect(line()!.closest("header")).not.toBeNull();
    // It takes no room, so what is read stays where it is.
    expect(line()!.className).toContain("absolute");
    expect(at).toBe(5000);
    fireEvent.click(line()!);
    expect(inSight()).toContain("Page 12");
    fireEvent.scroll(window);
    expect(line()).toBeNull();
  });

  it("does not read out the time or every step, only that the state is another one", async () => {
    const bot = await working();
    scrollTo(5000);
    expect(line()!.closest("[role=status], [aria-live]")).toBeNull();
    expect(screen.getByText("12 min", { selector: "header span" }).getAttribute("aria-hidden")).toBe("true");
    const state = document.querySelector("header [role=status]")!;
    expect(state.textContent).toBe("Running");
    bot.live = { ...bot.live!, activity: "Page 13" };
    await next();
    expect(line()!.textContent).toContain("Page 13");
    bot.live = null;
    await next();
    expect(line()).toBeNull();
    expect(document.querySelector("header [role=status]")).toBe(state);
    expect(state.textContent).not.toBe("Running");
    expect(at).toBe(5000);
  });
});

describe("a session from before the log", () => {
  /** What the bot can read now, and how it is held back. */
  function before(read?: (from: OlderRequest) => Promise<OlderResponse | null>) {
    const state = { wait: Promise.resolve() as Promise<unknown>, down: false };
    const data: AppData = {
      ...fixtureData,
      async older(id, from) {
        await state.wait;
        if (state.down) throw new Error("down");
        return read ? read(from) : fixtureData.older(id, from);
      },
    };
    render(
      <DataContext value={data}>
        <App />
      </DataContext>,
    );
    return state;
  }
  async function visit() {
    window.location.hash = threadHref(OLD_THREAD);
    await screen.findByRole("textbox", { name: "Message" });
    await settle();
  }

  it("opens at its last answer, however long that took to read", async () => {
    let come = () => {};
    const state = before();
    state.wait = new Promise<void>((done) => (come = done));
    await visit();
    expect(screen.getByText(/^Loading/)).toBeTruthy();
    // A tap while there is nothing to read is not reading.
    fireEvent.pointerDown(document.body);
    come();
    await settle();
    expect(inSight()).toContain("The curve is smooth now");
    expect(smooth).toBe(false);
  });

  it("reads on by itself where the last page had nothing to show", async () => {
    const asked: OlderRequest[] = [];
    const nothing: OlderResponse = { messages: [], cursor: "77" };
    before(async (from) => {
      asked.push(from);
      return !("before" in from) ? nothing : from.before === "77" ? { ...nothing, cursor: "76" } : fixtureData.older(OLD_THREAD, {});
    });
    await visit();
    await screen.findByText(/^The curve is smooth now/);
    expect(asked).toEqual([{}, { before: "77" }, { before: "76" }]);
    expect(screen.getByRole("button", { name: "Load older messages" })).toBeTruthy();
  });

  it("opens there too when it only worked the second time", async () => {
    const state = before();
    state.down = true;
    await visit();
    state.down = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await settle();
    expect(inSight()).toContain("The curve is smooth now");
  });

  it("keeps what is read in its place when more comes in above it", async () => {
    // Every part of the page is as high as any other here.
    const tall = () => document.querySelector("main")!.children.length * 100;
    vi.spyOn(document.documentElement, "scrollHeight", "get").mockImplementation(tall);
    const by = vi.spyOn(window, "scrollBy").mockImplementation((...to: unknown[]) => void (at += (to[0] as { top: number }).top));
    before();
    await visit();
    scrollTo(300);
    const was = tall();
    fireEvent.click(screen.getByRole("button", { name: "Load older messages" }));
    expect(by).not.toHaveBeenCalled();
    await settle();
    expect(tall()).toBeGreaterThan(was);
    expect(at).toBe(300 + tall() - was);
  });
});
