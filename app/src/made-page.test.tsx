import { readdirSync, readFileSync } from "node:fs";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { KnownEvent, PageTicket, ThreadEvent, ThreadResponse } from "../contract";
import { choices, fakeId, minutesAgo } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { MAIN_THREAD, mainThread } from "../fixtures/main-thread";
import { sketches } from "../fixtures/pictures";
import { App } from "./app";
import { createClient } from "./lib/client";
import { type AppData, DataContext } from "./lib/data";
import { createDevice, type Login, LoginContext } from "./lib/login";
import { Refused } from "./lib/refused";
import { homeHref, type PicturePlace, threadHref } from "./lib/router";

/** A page a session made: its card, and the page itself with what the app says around it. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const LATEST = mainThread.latest_id;
const [PAGE, RESULT] = [LATEST + 10, LATEST + 11];
const SENT = { state: "sent", at: minutesAgo(0), question: null, thread_id: MAIN_THREAD } as const;
const LABELS = ["One big number", "The printed table"];

const event = (id: number, kind: string, body: string, data: object): ThreadEvent =>
  ({ id, ts: minutesAgo(1), thread_id: MAIN_THREAD, kind, actor: "bot", source: "", message_id: fakeId(id), instance_id: null, body, data }) as ThreadEvent;

type Files = Extract<KnownEvent, { kind: "file" }>["data"];
const plain: Files = { files: [{ name: "designs.html", size: 4_100, title: "Three ways to draw it", open: "page" }] };
const drawn: Files = {
  files: [{ name: "designs.png", size: 9_000 }, { name: "designs.html", size: 4_100, title: "Three ways to draw it", open: "page" }],
  pictures: sketches("wide"),
};

let asked: PicturePlace[];
let answer: () => Promise<PageTicket>;
let secure: boolean;
let more: ThreadEvent[];
let picks: [id: string, button: string][];
let picking: Login["pick"] extends (...of: never[]) => infer R ? () => R : never;

const ticket = (scripts: PageTicket["scripts"], n = asked.length): PageTicket => ({ address: `/page/ticket-${n}`, scripts });

beforeEach(() => {
  [asked, picks, more, secure] = [[], [], [], true];
  answer = async () => ticket("on");
  picking = async () => SENT;
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:1");
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue();
  // jsdom does not say whether its address is a secure one.
  Object.defineProperty(window, "isSecureContext", { configurable: true, get: () => secure });
});
afterEach(() => {
  Reflect.deleteProperty(window, "isSecureContext");
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const settle = () => act(() => new Promise((done) => setTimeout(done, 30)));

async function open(files: Files = plain, buttons: boolean = false) {
  history.replaceState(null, "", homeHref());
  history.pushState(null, "", threadHref(MAIN_THREAD));
  const events = (): ThreadEvent[] => [
    ...(mainThread.events as ThreadEvent[]),
    event(PAGE, "file", "", files),
    event(RESULT, "result", "Here are both.\n\nWhich one shall it be?", {
      status: "completed", origin: "direct", shape: "inline", meta: {}, ...(buttons && { buttons: [choices("q-77", ...LABELS)] }),
    }),
    ...more,
  ];
  const data: AppData = {
    ...fixtureData,
    every: { page: 60_000, thread: 60_000 },
    async thread(id, request) {
      const got = await fixtureData.thread(id, request);
      const last = events().at(-1)!.id;
      return got && ({ ...got, events: events(), next_after: last, latest_id: last } as ThreadResponse);
    },
    picture: async () => new Blob(["a picture"], { type: "image/png" }),
    page: (_thread, place) => {
      asked.push(place);
      return answer();
    },
  };
  const device = createClient(createDevice()).login;
  const login: Login = {
    ...device,
    pick(_thread, id, button) {
      picks.push([id, button]);
      return picking();
    },
  };
  const shown = (
    <DataContext value={data}>
      {buttons ? <LoginContext value={login}><App /></LoginContext> : <App />}
    </DataContext>
  );
  const view = render(shown);
  await screen.findByRole("heading", { level: 1 });
  await settle();
  return view;
}
const card = () => screen.getByRole("button", { name: /^Three ways to draw it/ });
const dialog = () => screen.getByRole("dialog", { name: "Three ways to draw it" });
const frame = () => within(dialog()).getByTitle("Three ways to draw it") as HTMLIFrameElement;
const closed = () => waitFor(() => expect(screen.queryByRole("dialog", { name: "Three ways to draw it" })).toBeNull());

describe("the card of a page", () => {
  it("stands in the answer it belongs to, and nothing of the page is asked for yet", async () => {
    await open();
    const all = card().closest("article")!;
    expect(all.textContent).toContain("Here are both.");
    expect(all.textContent).not.toContain("designs.html");
    expect(document.querySelector("iframe")).toBeNull();
    expect(asked).toEqual([]);
  });

  it("owns the picture that came with it", async () => {
    await open(drawn);
    await waitFor(() => expect(card().querySelector("img")).not.toBeNull());
    const all = card().closest("article")!;
    expect(all.querySelectorAll("img").length).toBe(1);
    expect(all.querySelector(`a[href*="/picture/${PAGE}"]`)).toBeNull();
    expect(all.textContent).not.toContain("designs.png");
    fireEvent.click(card());
    await settle();
    expect(asked).toEqual([{ event: PAGE, at: 1 }]);
  });

  it("is a plain row with the name for a way to open that this app does not know", async () => {
    await open({ files: [{ name: "designs.html", size: 4_100, open: "hologram" as "page" }] });
    expect(screen.queryByRole("button", { name: /designs/ })).toBeNull();
    expect(screen.getByText("designs.html", { exact: false })).toBeTruthy();
  });
});

describe("the page", () => {
  it("is in a frame that may run scripts and nothing else, the one the hostile page was tried in", async () => {
    await open();
    fireEvent.click(card());
    await settle();
    expect(frame().getAttribute("src")).toBe("/page/ticket-1");
    const tried = /^ {4}frame: str = "([^"]*)"/m.exec(readFileSync("../scripts/test_page_walls.py", "utf8"))![1];
    expect([frame().getAttribute("sandbox"), tried]).toEqual(["allow-scripts", "allow-scripts"]);
    expect(frame().getAttribute("referrerpolicy")).toBe("no-referrer");
    expect(frame().hasAttribute("allow")).toBe(false);
    expect(frame().hasAttribute("allowfullscreen")).toBe(false);
  });

  it.each([
    ["browser", "This browser shows the page without its moving parts."],
    ["session", "A page of this session is shown without its moving parts."],
  ] as const)("says why it stands still (%s)", async (scripts, says) => {
    answer = async () => ticket(scripts);
    await open();
    fireEvent.click(card());
    await settle();
    expect(frame().getAttribute("sandbox")).toBe("");
    expect(dialog().textContent).toContain(says);
  });

  it("says who made it, and that it is on its way until it is there", async () => {
    await open();
    fireEvent.click(card());
    await settle();
    expect(dialog().textContent).toContain("Made by this session");
    expect(within(dialog()).getByText("Loading the page")).toBeTruthy();
    fireEvent.load(frame());
    expect(within(dialog()).queryByText("Loading the page")).toBeNull();
  });

  it("can be asked for again with a new ticket when it takes too long", async () => {
    await open();
    vi.useFakeTimers();
    fireEvent.click(card());
    await act(() => vi.advanceTimersByTimeAsync(13_000));
    expect(within(dialog()).getByText("This takes longer than it should.")).toBeTruthy();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Try again" }));
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(frame().getAttribute("src")).toBe("/page/ticket-2");
    expect(within(dialog()).getByText("Loading the page")).toBeTruthy();
  });

  it("says why it is not there", async () => {
    answer = () => Promise.reject(new TypeError("Failed to fetch"));
    await open();
    fireEvent.click(card());
    expect((await within(dialog()).findByRole("alert")).textContent).toContain("This page could not be loaded.");
    answer = () => Promise.reject(new Refused(404, "not_found", "The bot does not have this page any more.", null));
    fireEvent.click(within(dialog()).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(within(dialog()).getByRole("alert").textContent).toBe("The bot does not have this page any more."));
    expect(document.querySelector("iframe")).toBeNull();
  });

  it("is not asked for over plain http", async () => {
    secure = false;
    await open();
    fireEvent.click(card());
    await settle();
    expect(within(dialog()).getByRole("alert").textContent).toBe("Pages open only over the app's secure address (https).");
    expect(asked).toEqual([]);
  });
});

describe("closing it", () => {
  const ways: [name: string, close: () => void][] = [
    ["Close", () => fireEvent.click(within(dialog()).getByRole("button", { name: "Close" }))],
    ["Back", () => history.back()],
    ["Escape", () => fireEvent(dialog(), new Event("cancel", { cancelable: true }))],
  ];
  it.each(ways)("with %s ends at the session, and the next Back leaves that", async (_name, close) => {
    await open();
    for (let n = 0; n < 2; n++) {
      fireEvent.click(card());
      await settle();
      expect([location.hash, history.state.step]).toEqual([threadHref(MAIN_THREAD), true]);
      act(close);
      await closed();
      expect(document.querySelector("iframe")).toBeNull();
      await waitFor(() => expect(history.state?.step).toBeUndefined());
      expect(location.hash).toBe(threadHref(MAIN_THREAD));
    }
    act(() => history.back());
    await waitFor(() => expect(location.hash).toBe(homeHref()));
  });

  it("takes the page away before anything else", async () => {
    await open();
    fireEvent.click(card());
    await settle();
    const back = vi.spyOn(history, "back").mockImplementation(() => {
      expect(document.querySelector("iframe")).toBeNull();
    });
    fireEvent.click(within(dialog()).getByRole("button", { name: "Close" }));
    expect(back).toHaveBeenCalledTimes(1);
  });

  it("stays closed when the app starts again at this place", async () => {
    await open();
    fireEvent.click(card());
    await settle();
    const { state } = history;
    cleanup();
    expect(state.step).toBe(true);
    render(<DataContext value={fixtureData}><App /></DataContext>);
    await screen.findByRole("heading", { level: 1 });
    await settle();
    expect([document.querySelector("iframe"), document.querySelector("dialog[open]")]).toEqual([null, null]);
    expect(history.state?.step).toBeUndefined();
  });
});

describe("a browser that names its entries", () => {
  // jsdom has no `navigation`. As much of it as this needs.
  const fake = (keys: string[], now: string) => {
    const traverseTo = vi.fn((_key: string) => ({ committed: Promise.reject(new Error("another came first")), finished: Promise.resolve() }));
    Object.defineProperty(window, "navigation", {
      configurable: true,
      value: { currentEntry: { key: now }, entries: () => keys.map((key) => ({ key })), traverseTo },
    });
    return traverseTo;
  };
  afterEach(() => Reflect.deleteProperty(window, "navigation"));

  it("goes straight to the entry it came from, whatever the page put on top of it", async () => {
    await open();
    const traverseTo = fake(["home", "here"], "here");
    fireEvent.click(card());
    await settle();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Close" }));
    expect(traverseTo.mock.calls).toEqual([["here"]]);
    await closed();
  });

  it("stays where it is when that one was pushed out of the history", async () => {
    await open();
    const keys = ["home", "here"];
    const traverseTo = fake(keys, "here");
    fireEvent.click(card());
    await settle();
    keys.splice(0, 2, "rest");
    fireEvent.click(within(dialog()).getByRole("button", { name: "Close" }));
    await closed();
    expect([traverseTo.mock.calls.length, history.state, location.hash]).toEqual([0, { at: 0, from: null }, threadHref(MAIN_THREAD)]);
  });
});

describe("the choices under it", () => {
  const under = () => within(dialog()).getByRole("list", { name: "Choices" });

  it("are those of the answer, with its question", async () => {
    await open(plain, true);
    fireEvent.click(card());
    await settle();
    expect(within(under()).getAllByRole("button").map((b) => b.textContent)).toEqual(LABELS);
    expect(dialog().textContent).toContain("Which one shall it be?");
  });

  it("count once, also after a try that failed and from the other place", async () => {
    picking = () => Promise.reject(new TypeError("Failed to fetch"));
    await open(plain, true);
    fireEvent.click(card());
    await settle();
    fireEvent.click(within(under()).getByRole("button", { name: LABELS[1] }));
    await waitFor(() => expect(within(under()).getByRole("button", { name: LABELS[1] })).toHaveProperty("disabled", false));
    fireEvent.click(within(dialog()).getByRole("button", { name: "Close" }));
    await closed();
    picking = async () => SENT;
    fireEvent.click(screen.getByRole("button", { name: LABELS[1] }));
    await settle();
    expect(picks.length).toBe(2);
    expect(picks[0]).toEqual(picks[1]);
    expect(picks[0]![1]).toBe("choice:q-77:1");
  });

  it("lead away from the session once one is picked, as anywhere else", async () => {
    await open(plain, true);
    fireEvent.click(card());
    await settle();
    fireEvent.click(within(under()).getByRole("button", { name: LABELS[0] }));
    await waitFor(() => expect(location.hash).toBe(homeHref()));
    await closed();
  });

  it("show what was picked somewhere else while it is open", async () => {
    await open(plain, true);
    fireEvent.click(card());
    await settle();
    expect(under()).toBeTruthy();
    more = [
      event(RESULT + 1, "buttons_removed", "", { prefix: "choice:" }),
      event(RESULT + 2, "tap", "", { callback: "choice:q-77:1", label: LABELS[1] }),
    ].map((e) => ({ ...e, message_id: fakeId(RESULT) }));
    await act(async () => void window.dispatchEvent(new Event("online")));
    await settle();
    expect(within(dialog()).queryByRole("list", { name: "Choices" })).toBeNull();
    expect(dialog().textContent).toContain(`Picked: ${LABELS[1]}`);
    expect(asked.length).toBe(1);
  });

  it("are not there for a page that came without a question", async () => {
    await open();
    fireEvent.click(card());
    await settle();
    expect(within(dialog()).queryByRole("list")).toBeNull();
  });
});

describe("what the app never does", () => {
  const sources = readdirSync("src", { recursive: true, encoding: "utf8" })
    .filter((name) => /\.tsx?$/.test(name) && !/\.test\.tsx?$|^test-/.test(name))
    .map((name) => [name, readFileSync(`src/${name}`, "utf8")] as const);

  it("is listen to a page", () => {
    const listens = sources.filter(([, text]) => /(?:window|self|globalThis)\s*\.\s*(?:addEventListener\(\s*["'`]message|onmessage)|(?<![.\w])(?:addEventListener\(\s*["'`]message|onmessage\b)/.test(text));
    expect(listens.map(([name]) => name)).toEqual([]);
    expect(sources.length).toBeGreaterThan(50);
  });

  it("is give a frame more than scripts", () => {
    expect(sources.filter(([, text]) => /<iframe|allow-(?:same-origin|top|popups|forms|modals|downloads)/.test(text)).map(([name]) => name)).toEqual(["components/made-page.tsx"]);
    expect(sources.find(([name]) => name === "components/made-page.tsx")![1].match(/allow-[\w-]+/g)).toEqual(["allow-scripts"]);
  });

  it("is keep a page, or answer for one", () => {
    const worker = readFileSync("public/worker.js", "utf8");
    const listeners: Record<string, (event: unknown) => void> = {};
    const self = { addEventListener: (name: string, on: (event: unknown) => void) => void (listeners[name] = on), registration: { scope: "https://bot.example.ts.net/" }, location: new URL("https://bot.example.ts.net/worker.js") };
    new Function("self", "caches", "indexedDB", worker)(self, {}, {});
    for (const mode of ["navigate", "no-cors"]) {
      const respondWith = vi.fn();
      listeners.fetch!({ request: { url: "https://bot.example.ts.net/page/abc", method: "GET", mode, destination: "iframe", headers: new Headers() }, respondWith, waitUntil: () => {} });
      expect(respondWith).not.toHaveBeenCalled();
    }
  });
});
