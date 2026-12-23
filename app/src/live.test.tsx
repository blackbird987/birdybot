import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ThreadResponse } from "../contract";
import { fakeId, NOW, recorder } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { BUSY_REPO, busyHome, MAIN_THREAD, repoPage, summaries } from "../fixtures/home";
import { App } from "./app";
import { createClient, Refused } from "./lib/client";
import { type AppData, DataContext, joinPages, mergeNewest } from "./lib/data";
import { createDevice, deviceName, LoginContext } from "./lib/login";
import { homeHref, pairHref, repoHref, threadHref } from "./lib/router";

/** The app on a bot that answers, refuses, changes and disappears. */

const scrollTo = vi.fn();
window.scrollTo = scrollTo as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const KEY = "own-app:device";
const TOKEN = "a-token-of-an-invented-phone";
const CODE = "QX7M-4RTB";
let hidden = false;
Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });

type Answer = { status?: number; body?: unknown; headers?: Record<string, string> };
type Handler = (path: string, init: RequestInit & { headers: Record<string, string> }) => Answer | Promise<Answer>;
let calls: { path: string; init: RequestInit & { headers: Record<string, string> } }[] = [];
let handler: Handler;

beforeEach(() => {
  history.replaceState(null, "", "#/");
  localStorage.clear();
  hidden = false;
  calls = [];
  handler = usual;
  scrollTo.mockClear();
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit & { headers: Record<string, string> }) => {
    expect(url.href.startsWith(new URL("api/v1/", document.baseURI).href)).toBe(true);
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    calls.push({ path, init });
    const { status = 200, body, headers } = await handler(path, init);
    return new Response(body === undefined ? null : JSON.stringify(body), {
      status,
      headers: { Date: new Date(NOW * 1000).toUTCString(), ...headers },
    });
  });
});
afterEach(() => vi.unstubAllGlobals());

const refuse = (status: number, code: string, message: string, retry_after?: number): Answer => ({
  status,
  body: { error: { code, message, ...(retry_after === undefined ? {} : { retry_after }) } },
});
const down = () => Promise.reject(new TypeError("Failed to fetch"));

/** Lets the token in, and takes the code. */
const usual: Handler = async (path, init) => {
  if (path === "pair") {
    const { code } = JSON.parse(String(init.body)) as { code: string };
    return code === CODE ? { body: { token: TOKEN, name: "Phone" } } : refuse(401, "unauthorized", "That code is not right.");
  }
  if (init.headers.Authorization !== `Bearer ${TOKEN}`) return refuse(401, "unauthorized", "This device is not paired.");
  if (path === "home") return { body: busyHome };
  const [, id] = /^threads\/(\d+)\?/.exec(path) ?? [];
  const thread = id && (await fixtureData.thread(id, { limit: 300 }));
  if (thread) return { body: thread };
  const [, name] = /^repos\/([^/]+)$/.exec(path) ?? [];
  if (name === BUSY_REPO) return { body: repoPage(name) };
  return refuse(404, "not_found", "There is no such thing.");
};

const paired = () => {
  localStorage.setItem(KEY, TOKEN);
  return createClient(createDevice());
};

describe("the client", () => {
  it("shows its token on every question, and no cookies", async () => {
    const { data } = paired();
    expect((await data.home("busy")).repos).toHaveLength(busyHome.repos.length);
    expect(calls.map((c) => c.path)).toEqual(["home"]);
    expect(calls[0]!.init.headers.Authorization).toBe(`Bearer ${TOKEN}`);
    expect(calls[0]!.init.credentials).toBe("omit");
    expect(calls[0]!.init.method ?? "GET").toBe("GET");
    expect(calls[0]!.path).not.toContain(TOKEN);
  });

  it("asks nothing without a token", async () => {
    const { data } = createClient(createDevice());
    await expect(data.home("busy")).rejects.toThrow();
    expect(calls).toEqual([]);
  });

  it("gives back the same object when nothing changed", async () => {
    let version = 1;
    handler = (_, init) => {
      const etag = `"${version}"`;
      return init.headers["If-None-Match"] === etag ? { status: 304, headers: { ETag: etag } } : { body: { version }, headers: { ETag: etag } };
    };
    const { data } = paired();
    const first = await data.home("busy");
    expect(calls[0]!.init.headers).not.toHaveProperty("If-None-Match");
    expect(await data.home("busy")).toBe(first);
    version = 2;
    expect(await data.home("busy")).toEqual({ version: 2 });
    expect(await data.home("busy")).not.toBe(first);
    // An older page never changes under the same address, so it is not kept.
    await data.thread("1", { before: 5 });
    await data.thread("1", { before: 5 });
    expect(calls.at(-1)!.init.headers).not.toHaveProperty("If-None-Match");
  });

  it("asks for one part of a thread, a family and the archive", async () => {
    const { data } = paired();
    await data.thread("12", { limit: 300 });
    await data.thread("12", { before: 40, limit: 300 });
    await data.family("12", { round: null });
    await data.family("12", { round: 2, cursor: "17.5~9" });
    await data.archive("a/b c", "17.5~9");
    expect(calls.map((c) => c.path)).toEqual([
      "threads/12?limit=300", "threads/12?before=40&limit=300", "threads/12/family?round=none",
      "threads/12/family?round=2&cursor=17.5%7E9", "repos/a%2Fb%20c/archive?cursor=17.5%7E9",
    ]);
  });

  it("says null for what does not exist, and why it was refused", async () => {
    const { data } = paired();
    expect(await data.thread("404", {})).toBeNull();
    expect(await data.repo("nothing")).toBeNull();
    handler = () => refuse(503, "unavailable", "The bot is starting.", 4);
    const error = await data.home("busy").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(Refused);
    expect(error).toMatchObject({ status: 503, code: "unavailable", said: "The bot is starting.", retryAfter: 4 });
    // Something else answers on this address, like a proxy.
    handler = () => ({ status: 502 });
    await expect(data.home("busy")).rejects.toMatchObject({ status: 502, code: null, said: null });
  });

  it("forgets a token that is refused, but not a newer one", async () => {
    const { data, login } = paired();
    let answer: (a: Answer) => void = () => {};
    handler = () => new Promise((done) => (answer = done));
    const late = data.home("busy").catch((e: unknown) => e);
    await waitFor(() => expect(calls).toHaveLength(1));
    login.device.keep("newer");
    answer(refuse(401, "unauthorized", "No."));
    expect(await late).toMatchObject({ status: 401 });
    expect(login.device.token()).toBe("newer");
    handler = () => refuse(401, "unauthorized", "No.");
    await expect(data.home("busy")).rejects.toMatchObject({ status: 401 });
    expect(login.device.token()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("has the time of the bot, and does not wobble with it", async () => {
    const { data } = paired();
    await data.home("busy");
    expect(Math.abs(data.now() - NOW)).toBeLessThan(3);
    const before = data.now();
    await data.home("busy");
    expect(data.now() - before).toBeLessThan(1);
  });

  it("knows what to call this device", () => {
    const phone = "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0 Mobile Safari/537.36";
    expect(deviceName(phone)).toBe("Android Chrome");
    expect(deviceName("Mozilla/5.0 (iPhone; CPU iPhone OS 20_0 like Mac OS X) AppleWebKit/605 Version/20.0 Safari/604")).toBe("iPhone Safari");
    expect(deviceName("curl")).toBe("Device");
  });
});

function start(hash: string, { data, login } = createClient(createDevice())) {
  history.replaceState(null, "", hash);
  const { container } = render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  return container;
}
const codeField = () => screen.getByRole<HTMLInputElement>("textbox", { name: "Code" });
const connect = () => fireEvent.click(screen.getByRole("button", { name: "Connect" }));

describe("connecting this device", () => {
  it("takes the code out of the address, and uses it only after a tap", async () => {
    const container = start(`${pairHref()}/${CODE}`);
    expect(codeField().value).toBe(CODE);
    expect(window.location.hash).toBe(pairHref());
    expect(JSON.stringify(history.state)).not.toContain(CODE);
    expect(container.textContent).toContain("/app pair");
    await act(() => new Promise((done) => setTimeout(done, 30)));
    expect(calls).toEqual([]);
    connect();
    await screen.findByRole("heading", { level: 2, name: /Needs you/ });
    expect(calls[0]!.path).toBe("pair");
    expect(calls[0]!.init.method).toBe("POST");
    expect(JSON.parse(String(calls[0]!.init.body))).toEqual({ code: CODE, name: expect.any(String) });
    expect(localStorage.getItem(KEY)).toBe(TOKEN);
    expect(window.location.hash).toBe(homeHref());
    expect(container.textContent).not.toContain(CODE);
    expect(container.querySelector("input, textarea, select, form")).toBeNull();
  });

  it("is what every address shows without a token, and then goes on to that address", async () => {
    start(threadHref(MAIN_THREAD));
    expect(codeField().value).toBe("");
    fireEvent.change(codeField(), { target: { value: ` ${CODE} ` } });
    connect();
    const title = summaries.find((t) => t.id === MAIN_THREAD)!.title;
    await screen.findByRole("heading", { level: 1, name: title });
    expect(window.location.hash).toBe(threadHref(MAIN_THREAD));
  });

  it("says what went wrong, and can be tried again", async () => {
    start(`${pairHref()}/WRONG`);
    connect();
    expect((await screen.findByRole("alert")).textContent).toContain("Run /app pair again");
    handler = () => refuse(429, "rate_limited", "Too many tries.", 40);
    connect();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Too many tries"));
    handler = down;
    connect();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Is Tailscale on?"));
    expect(localStorage.getItem(KEY)).toBeNull();
    handler = usual;
    fireEvent.change(codeField(), { target: { value: CODE } });
    connect();
    await screen.findByRole("heading", { level: 2, name: /Needs you/ });
  });

  it("works with a link that is opened while the app is", async () => {
    start(pairHref());
    window.location.hash = `${pairHref()}/${CODE}`;
    await waitFor(() => expect(codeField().value).toBe(CODE));
    expect(window.location.hash).toBe(pairHref());
    expect(JSON.stringify(history.state)).not.toContain(CODE);
  });

  it("comes back when this device is forgotten, and nothing stays on the screen", async () => {
    const container = start(repoHref(BUSY_REPO), paired());
    await screen.findByRole("heading", { level: 1, name: BUSY_REPO });
    handler = () => refuse(401, "unauthorized", "This device is not paired.");
    act(() => void window.dispatchEvent(new Event("online")));
    await screen.findByRole("heading", { name: "Connect this device" });
    expect(container.textContent).not.toContain(BUSY_REPO);
    expect(localStorage.getItem(KEY)).toBeNull();
    const asked = calls.length;
    act(() => void window.dispatchEvent(new Event("online")));
    expect(calls).toHaveLength(asked);
  });
});

const FAST = 15;
const TALK = summaries.find((t) => t.id === fakeId(399))!;
const you = { actor: "owner", source: "user_message" } as const;

/** A thread that can go on while somebody looks at it. */
function talk() {
  const r = recorder(TALK.id, 1);
  r.add(30, "inbound", "First question", {}, { ...you, msg: 1 });
  r.add(29, "progress", "Thinking", { state: "started" }, { msg: 2 });
  r.add(28, "progress", "", { state: "finished" }, { msg: 2, run: "q-1" });
  r.add(28, "result", "First answer.", { status: "completed", buttons: [] }, { msg: 3, run: "q-1" });
  const page = (more: Partial<ThreadResponse> = {}): ThreadResponse => ({
    thread: TALK, events: [...r.events], next_after: r.events.at(-1)!.id, has_more: false, has_earlier: false,
    latest_id: r.events.at(-1)!.id, log_started_at: null, live: null, family: null, ...more,
  });
  return { r, page };
}
type Live = { data: AppData; asked: () => number; show: (load: () => Promise<ThreadResponse>) => void };
function changing(first: () => Promise<ThreadResponse>): Live {
  let load = first;
  let asked = 0;
  return {
    data: {
      ...fixtureData,
      every: { page: FAST, thread: FAST },
      thread: () => {
        asked++;
        return load();
      },
    },
    asked: () => asked,
    show: (next) => (load = next),
  };
}
async function watch(live: Live) {
  history.replaceState(null, "", threadHref(TALK.id));
  const { container } = render(
    <DataContext value={live.data}>
      <App />
    </DataContext>,
  );
  await screen.findByText("First answer.");
  return container;
}
const another = async (live: Live, times = 2) => {
  const before = live.asked();
  await waitFor(() => expect(live.asked()).toBeGreaterThanOrEqual(before + times));
};

describe("a page that is open", () => {
  it("asks again, and shows what is new without moving", async () => {
    const { r, page } = talk();
    const same = page();
    const live = changing(async () => same);
    const container = await watch(live);
    const scrolls = scrollTo.mock.calls.length;
    const answer = screen.getByText("First answer.");
    await another(live, 3);
    r.add(5, "inbound", "Second question", {}, { ...you, msg: 4 });
    r.add(4, "result", "Second answer.", { status: "completed", buttons: [] }, { msg: 5, run: "q-2" });
    const next = page();
    live.show(async () => next);
    await screen.findByText("Second answer.");
    // The one you were reading is the same element still, and open.
    expect(screen.getByText("First answer.")).toBe(answer);
    expect(container.querySelectorAll("[data-last-turn]")).toHaveLength(1);
    expect(scrollTo.mock.calls).toHaveLength(scrolls);
    cleanup();
    // Coming in now, it is an earlier one.
    render(
      <DataContext value={live.data}>
        <App />
      </DataContext>,
    );
    await screen.findByText("Second answer.");
    expect(screen.queryByText("First answer.")).toBeNull();
    expect(screen.getByRole("button", { name: /First question/ }).getAttribute("aria-expanded")).toBe("false");
  });

  it("keeps what it had when the bot is gone, says so, and recovers", async () => {
    const { page } = talk();
    const same = page();
    const live = changing(async () => same);
    await watch(live);
    live.show(() => Promise.reject(new TypeError("Failed to fetch")));
    await screen.findByText(/This is from earlier/);
    expect(screen.getByText("First answer.")).toBeTruthy();
    live.show(async () => same);
    await waitFor(() => expect(screen.queryByText(/This is from earlier/)).toBeNull());
    expect(screen.getByText("First answer.")).toBeTruthy();
  });

  it("recovers from a first answer that did not come", async () => {
    const { page } = talk();
    const live = changing(() => Promise.reject(new TypeError("Failed to fetch")));
    history.replaceState(null, "", threadHref(TALK.id));
    render(
      <DataContext value={live.data}>
        <App />
      </DataContext>,
    );
    await screen.findByText("This could not be loaded");
    live.show(async () => page());
    await screen.findByText("First answer.");
  });

  it("asks nothing while nobody can see it, and at once after that", async () => {
    const { page } = talk();
    const live = changing(async () => page());
    await watch(live);
    hidden = true;
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await act(() => new Promise((done) => setTimeout(done, FAST * 2)));
    const before = live.asked();
    await act(() => new Promise((done) => setTimeout(done, FAST * 8)));
    expect(live.asked()).toBe(before);
    hidden = false;
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    expect(live.asked()).toBe(before + 1);
    await another(live);
  });

  it("shows the newest answer, also when an older one comes in after it", async () => {
    const { r, page } = talk();
    const old = page();
    let slow: (page: ThreadResponse) => void = () => {};
    const live = changing(async () => old);
    await watch(live);
    live.show(() => new Promise((done) => (slow = done)));
    await another(live, 1);
    r.add(5, "inbound", "Second question", {}, { ...you, msg: 4 });
    const next = page();
    live.show(async () => next);
    act(() => void window.dispatchEvent(new Event("online")));
    await screen.findAllByText("Second question");
    await act(async () => slow(old));
    expect(screen.getAllByText("Second question").length).toBeGreaterThan(0);
  });

  it("with sample data never asks again", async () => {
    let asked = 0;
    const data: AppData = { ...fixtureData, home: (sample) => (asked++, fixtureData.home(sample)) };
    render(
      <DataContext value={data}>
        <App />
      </DataContext>,
    );
    await screen.findByRole("heading", { level: 2, name: /Needs you/ });
    act(() => void window.dispatchEvent(new Event("online")));
    expect(asked).toBe(1);
  });
});

describe("text that was taken out of the log", () => {
  const purged = (events: ThreadResponse["events"], id: number) =>
    events.map((e) => (e.id === id ? { ...e, body: "", data: { purged: true } } : e)) as ThreadResponse["events"];

  it("does not stay on this device", async () => {
    const { r, page } = talk();
    const live = changing(async () => page());
    const container = await watch(live);
    const secret = r.events.find((e) => e.kind === "result")!.id;
    r.add(1, "removed", "", { count: 1, events: [secret] }, {});
    const events = purged(r.events, secret);
    live.show(async () => page({ events }));
    await waitFor(() => expect(container.textContent).not.toContain("First answer."));
  });

  it("takes the pages along that were loaded before it", () => {
    const { r, page } = talk();
    for (let n = 0; n < 6; n++) r.add(6 - n, "message", `Line ${n}`, {}, { msg: 10 + n });
    const whole = page();
    const newest = (events: ThreadResponse["events"]) => page({ events: events.slice(-4), has_earlier: true });
    expect(mergeNewest(whole, newest(whole.events))!.events).toHaveLength(whole.events.length);
    r.add(0, "removed", "", { count: 1 }, {});
    const after = newest(r.events);
    expect(mergeNewest(whole, after)).toBe(after);
    // Once that is what we have, the same event is no news.
    const grown = { ...after, events: r.events.slice(-6) };
    expect(mergeNewest(grown, after)!.events).toHaveLength(6);
  });
});

describe("a list in pages", () => {
  const page = (items: string, cursor: string | null) => ({ items: [...items], cursor });
  const join = (first: string, before: string, cursor: string | null = "f") =>
    joinPages(page(first, "x"), page(before, cursor), (item) => item);
  it("keeps what was loaded behind a new first page", () => {
    expect(join("abc", "abcdef")).toEqual(page("abcdef", "f"));
    expect(join("nab", "abcdef", null)).toEqual(page("nabcdef", null));
  });
  it("puts what moved up in its new place only", () => {
    expect(join("eab", "abcdef")).toEqual(page("eabcdf", "f"));
  });
  it("starts over when the two do not touch", () => {
    expect(join("xyz", "abcdef")).toEqual(page("xyz", "x"));
    expect(joinPages(page("ab", null), page("abcdef", "f"), (item) => item)).toEqual(page("ab", null));
    expect(joinPages(page("ab", "b"), null, (item) => item)).toEqual(page("ab", "b"));
  });
});
