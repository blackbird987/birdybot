import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import type {
  ActionRequest, BranchAction, HoldAnswerRequest, HoldQuestion, PickRequest, PutOffRequest, SayRequest, ThreadResponse,
} from "../contract";
import { fakeId, NO_ACTIONS, NOW, recorder } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { BUSY_REPO, busyHome, LONG_REPO, MAIN_THREAD, repoPage, summaries } from "../fixtures/home";
import { RESULTS_REPO } from "../fixtures/live";
import { settings } from "../fixtures/settings";
import { App } from "./app";
import { createClient } from "./lib/client";
import { type AppData, DataContext, joinPages, mergeNewest } from "./lib/data";
import { backAt, laterOptions, momentOf, ownTime, SHORT_LIST, whenShort } from "./lib/later";
import { createDevice, deviceName, LoginContext } from "./lib/login";
import { GOES, LET_GO, MAX_CHARS } from "./lib/outbox";
import { awayBy } from "./lib/reach";
import { NoAnswer, Refused, UNKNOWN } from "./lib/refused";
import { askHref, devicesHref, homeHref, liveHref, newHref, pairHref, repoHref, threadHref } from "./lib/router";
import { computer } from "./test-media";
import { groupSessions } from "./lib/sessions";

/** The app on a bot that answers, refuses, changes and disappears. */

const scrollTo = vi.fn();
window.scrollTo = scrollTo as typeof window.scrollTo;
const scrollIntoView = vi.fn();
Element.prototype.scrollIntoView = scrollIntoView;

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
    const body = () => ({ version, pinned: [], inbox: 0, actions: { started: [] } });
    handler = (_, init) => {
      const etag = `"${version}"`;
      return init.headers["If-None-Match"] === etag ? { status: 304, headers: { ETag: etag } } : { body: body(), headers: { ETag: etag } };
    };
    const { data } = paired();
    const first = await data.home("busy");
    expect(calls[0]!.init.headers).not.toHaveProperty("If-None-Match");
    expect(await data.home("busy")).toBe(first);
    version = 2;
    expect(await data.home("busy")).toEqual(body());
    expect(await data.home("busy")).not.toBe(first);
    // An older page never changes under the same address, so it is not kept.
    await data.thread("1", { before: 5 });
    await data.thread("1", { before: 5 });
    expect(calls.at(-1)!.init.headers).not.toHaveProperty("If-None-Match");
  });

  it("reads the answers of a bot that went back to an earlier version", async () => {
    const { pinned: _pinned, inbox: _inbox, ...home } = busyHome;
    handler = async (path, init) => {
      if (init.headers["If-None-Match"]) return { status: 304 };
      const headers = { ETag: '"1"' };
      if (path === "home") return { body: home, headers };
      const thread = (await fixtureData.thread(TALK.id, { limit: 300 }))!;
      const { started: _started, ...actions } = thread.actions;
      return { body: { ...thread, actions }, headers };
    };
    const { data } = paired();
    const first = await data.home("busy");
    expect([first.pinned, first.inbox]).toEqual([[], 0]);
    expect(await data.home("busy")).toBe(first);
    const thread = await data.thread(TALK.id, { limit: 300 });
    expect(thread!.actions.started).toEqual([]);
    expect(await data.thread(TALK.id, { limit: 300 })).toBe(thread);
  });

  it("says of a list that did not change that it still holds now", async () => {
    let at = NOW;
    handler = (_, init) => {
      const headers = { ETag: '"1"', Date: new Date(at * 1000).toUTCString() };
      return init.headers["If-None-Match"] ? { status: 304, headers } : { body: { ...busyHome, actions: { started: [] }, generated_at: NOW }, headers };
    };
    const { data } = paired();
    const first = await data.home("busy");
    expect(await data.home("busy")).toBe(first);
    at += 90;
    expect(await data.home("busy")).toEqual({ ...first, generated_at: NOW + 90 });
    expect(first.generated_at).toBe(NOW);
    // A conversation has nothing that runs out.
    const thread = await data.thread("12", { limit: 300 });
    at += 90;
    expect(await data.thread("12", { limit: 300 })).toBe(thread);
  });

  it("asks for one part of a thread, a family and the archive", async () => {
    const { data } = paired();
    await data.thread("12", { limit: 300 });
    await data.thread("12", { before: 40, limit: 300 });
    await data.family("12", { round: null });
    await data.family("12", { round: 2, cursor: "17.5~9" });
    await data.archive("a/b c", "17.5~9");
    await data.latest("a/b c");
    expect(calls.map((c) => c.path)).toEqual([
      "threads/12?limit=300", "threads/12?before=40&limit=300", "threads/12/family?round=none",
      "threads/12/family?round=2&cursor=17.5%7E9", "repos/a%2Fb%20c/archive?cursor=17.5%7E9",
      "repos/a%2Fb%20c/latest",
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

  it("tells no answer from a no", async () => {
    const { data } = paired();
    const why = (error: unknown) => awayBy(error);
    handler = down;
    expect(await data.home("busy").catch(why)).toBe("pc");
    handler = () => ({ status: 502 });
    expect(await data.home("busy").catch(why)).toBe("bot");
    for (const status of [401, 421, 500, 503]) {
      handler = () => refuse(status, "internal", "No.");
      expect(await data.home("busy").catch(why)).toBeNull();
    }
    handler = () => ({ status: 500 });
    expect(await data.home("busy").catch(why)).toBeNull();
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
    // The installed apps add their own name to the one of the browser in them.
    expect(deviceName(`${phone} OwnApp/1.0.0`)).toBe("Android app");
    expect(deviceName("Mozilla/5.0 (X11; Linux x86_64) Chrome/150.0 Safari/537.36 OwnApp/1.2")).toBe("Linux app");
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
    expect(container.textContent).toContain("under Devices and apps, or with /app pair in Discord, or on the bot's PC with python scripts/app_pair.py");
    await act(() => new Promise((done) => setTimeout(done, 30)));
    expect(calls).toEqual([]);
    connect();
    await screen.findByRole("heading", { level: 2, name: "Inbox" });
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
    expect((await screen.findByRole("alert")).textContent).toContain("Ask for a new one");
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
    await screen.findByRole("heading", { level: 2, name: "Inbox" });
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

it("connects the Android app only from a page with https, because the app takes nothing else", async () => {
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (Linux; Android 16) Chrome/150.0 Mobile Safari/537.36");
  onTestFinished(() => void vi.restoreAllMocks());
  handler = async (path, init) => (path === "devices" ? { body: await fixtureData.devices() } : usual(path, init));
  start(devicesHref(), paired());
  await screen.findByRole("link", { name: "Download the app" });
  expect(window.location.protocol).toBe("http:");
  expect(screen.getByText(/only takes an address with https/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Connect the app" })).toBeNull();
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
    latest_id: r.events.at(-1)!.id, log_started_at: null, live: null, resting: null,
    actions: NO_ACTIONS, item: null, family: null, waiting: [], interrupt: null, live_page: false, voice: true, files: [], settings: settings(), ...more,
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
    const scrolls = () => scrollTo.mock.calls.length + scrollIntoView.mock.calls.length;
    const before = scrolls();
    const answer = screen.getByText("First answer.");
    await another(live, 3);
    r.add(5, "inbound", "Second question", {}, { ...you, msg: 4 });
    r.add(4, "result", "Second answer.", { status: "completed", buttons: [] }, { msg: 5, run: "q-2" });
    const next = page();
    live.show(async () => next);
    await screen.findByText("Second answer.");
    // The one you were reading is the same element still, and open.
    expect(screen.getByText("First answer.")).toBe(answer);
    expect(container.querySelectorAll("section[data-spot]")).toHaveLength(2);
    expect(scrolls()).toBe(before);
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

  it("says when the PC or the bot is away, keeps what is there, and stays as it was after a no", async () => {
    const { page } = talk();
    const live = changing(async () => page());
    await watch(live);
    const says = async (text: RegExp, load: () => Promise<ThreadResponse>) => {
      live.show(load);
      const line = await screen.findByText(text);
      expect(screen.getByText("First answer.")).toBeTruthy();
      return line.textContent;
    };
    await says(/This is from earlier.*PC can\u2019t be reached.*Tailscale is off on this device/, () => Promise.reject(new NoAnswer("Nothing")));
    await says(/This is from earlier.*bot isn\u2019t answering right now. It may be starting/, () => Promise.reject(new Refused(502, null, null, null)));
    await says(/This is from earlier. The newest could not be loaded/, () => Promise.reject(new Refused(500, "internal", "It broke.", null)));
    live.show(async () => page());
    await waitFor(() => expect(screen.queryByText(/This is from earlier/)).toBeNull());
  });

  it("asks again on a tap when it was opened without the PC, and does not load itself again", async () => {
    const { page } = talk();
    const live = changing(() => Promise.reject(new NoAnswer("Nothing")));
    live.data.every = { page: 60_000, thread: 60_000 };
    history.replaceState(null, "", threadHref(TALK.id));
    render(
      <DataContext value={live.data}>
        <App />
      </DataContext>,
    );
    expect((await screen.findByRole("alert")).textContent).toContain("The PC can\u2019t be reached");
    live.show(async () => page());
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("First answer.");
    expect(live.asked()).toBe(2);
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
    await screen.findByRole("heading", { level: 2, name: "Inbox" });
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

type Told = SayRequest & PickRequest & ActionRequest & PutOffRequest & HoldAnswerRequest;
/** A session on a bot that takes messages, unless `answer` says otherwise. */
function session(answer: (path: string, body: Told) => Answer | Promise<Answer> = () => sent) {
  const thread = talk();
  const told: ({ path: string; id: string } & Partial<Told>)[] = [];
  let reply = answer;
  let more: Partial<ThreadResponse> = {};
  /** What became of a message, for when the app asks. */
  let fate: Answer | null = null;
  handler = async (path, init) => {
    if (path.startsWith("sends/") && init.method !== "POST") return fate ?? refuse(404, "not_found", "The bot has nothing with this id.");
    if (init.method !== "POST") return path.startsWith(`threads/${TALK.id}?`) ? { body: thread.page(more) } : usual(path, init);
    expect(init.headers["Content-Type"]).toBe("application/json");
    const body = JSON.parse(String(init.body)) as Told;
    told.push({ path, ...body });
    const got = await reply(path, body);
    if ((got.body as { state?: string }).state === "held") fate = { body: { ...(got.body as object), thread_id: TALK.id } };
    return got;
  };
  return {
    ...thread,
    told,
    reply: (next: typeof answer) => (reply = next),
    /** From now on that is what the bot says about a message. Null: it has nothing like it. */
    became: (next: Answer | null) => (fate = next),
    /** What the page says from now on, besides its events. */
    says: (next: Partial<ThreadResponse>) => (more = { ...more, ...next }),
    /** What the bot puts in its log when a message arrived. */
    arrived: (id: string, text: string) =>
      thread.r.add(0, "inbound", text, { client_id: id, message_ids: [fakeId(70)] }, { ...you, msg: 70 }),
  };
}
const sent: Answer = { body: { state: "sent", at: NOW } };
const asked: HoldQuestion = { hold: "h-1", text: "One word in it looks like a key. What is it?", choices: ["secret", "not_secret"] };
const held: Answer = { body: { state: "held", at: null, question: asked } };

const field = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
const sendButton = () => screen.getByRole<HTMLButtonElement>("button", { name: "Send" });
const write = (text: string) => fireEvent.change(field(), { target: { value: text } });
const say = (text: string) => {
  write(text);
  fireEvent.click(sendButton());
};
const onTheWay = () => screen.queryByRole("region", { name: "Sent from here" });
const again = () => fireEvent.click(screen.getByRole("button", { name: "Try again" }));
/** The home page, by the group that is always on it. */
const home = () => screen.findByRole("heading", { level: 2, name: "Inbox" });
const goTo = (href: string) => act(() => void (window.location.hash = href));
async function open() {
  goTo(threadHref(TALK.id));
  await screen.findByText("First answer.");
}
/** From the home page, so that is where leaving leads to. */
async function enter(client = paired()) {
  const container = start(homeHref(), client);
  await home();
  await open();
  return container;
}
/** What a phone does with a page it does not have room for, and coming back to it. */
async function reopen() {
  cleanup();
  await enter(createClient(createDevice()));
}
/** What did not get out, on top of a list. */
const notSent = () => screen.findByRole("region", { name: "Not sent" });
/** Those that go again by themselves. */
const notYet = () => screen.findByRole("region", { name: "Not sent yet" });
/** What the browser does when a page is closed. */
const closed = () => window.dispatchEvent(new Event("pagehide"));
const noteText = () => screen.getAllByRole("status").map((status) => status.textContent);

describe("writing to a session", () => {
  it("sends it, and shows it until the thread has it", async () => {
    let answer: (a: Answer) => void = () => {};
    const { told, arrived } = session(() => new Promise((done) => (answer = done)));
    const container = await enter();
    expect(sendButton().disabled).toBe(true);
    write("  \n ");
    expect(sendButton().disabled).toBe(true);
    say(" Make it blue\nand round ");
    expect(told).toEqual([{ path: `threads/${TALK.id}/messages`, id: expect.stringMatching(/^[0-9a-f]{32}$/), text: "Make it blue\nand round" }]);
    expect(calls.at(-1)!.init.headers.Authorization).toBe(`Bearer ${TOKEN}`);
    await home();
    expect(window.location.hash).toBe(homeHref());
    await open();
    expect(field().value).toBe("");
    expect(onTheWay()!.textContent).toContain("Make it blue\nand round");
    expect(onTheWay()!.textContent).toContain("Sending");
    arrived(told[0]!.id, "Make it blue\nand round");
    await act(async () => answer(sent));
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(onTheWay()).toBeNull());
    expect(container.textContent!.split("Make it blue")).toHaveLength(2 + screen.queryAllByRole("heading", { name: /Make it blue/ }).length);
    // It is off the screen a moment before it is out of storage.
    await waitFor(() => expect(Object.keys(localStorage)).toEqual([KEY]));
  });

  it("says that it was sent only when the bot did", async () => {
    let answer: (a: Answer) => void = () => {};
    session(() => new Promise((done) => (answer = done)));
    await enter();
    say("Go on");
    await home();
    await open();
    expect(onTheWay()!.textContent).not.toContain("Sent");
    await act(async () => answer(sent));
    await waitFor(() => expect(onTheWay()!.textContent).toContain("Sent"));
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("has Enter for a new line, and Ctrl or Cmd with it to send", async () => {
    const { told } = session();
    await enter();
    write("One");
    expect(fireEvent.keyDown(field(), { key: "Enter" })).toBe(true);
    expect(fireEvent.keyDown(field(), { key: "Enter", ctrlKey: true, isComposing: true })).toBe(true);
    expect(told).toHaveLength(0);
    expect(fireEvent.keyDown(field(), { key: "Enter", ctrlKey: true })).toBe(false);
    await home();
    await open();
    write("Two");
    fireEvent.keyDown(field(), { key: "Enter", metaKey: true });
    await waitFor(() => expect(told.map((t) => t.text)).toEqual(["One", "Two"]));
    expect(new Set(told.map((t) => t.id)).size).toBe(2);
  });

  it("keeps what you were writing, per session", async () => {
    session();
    await enter();
    write("Half a thou");
    await reopen();
    expect(field().value).toBe("Half a thou");
    cleanup();
    start(threadHref(MAIN_THREAD));
    await waitFor(() => expect(field().value).toBe(""));
    await reopen();
    write("");
    await reopen();
    expect(field().value).toBe("");
  });

  it("does not send what is too long, and says how long it is", async () => {
    session();
    await enter();
    write("\u{1F6A2}".repeat(MAX_CHARS));
    expect(sendButton().disabled).toBe(false);
    write("a".repeat(MAX_CHARS + 1));
    expect(sendButton().disabled).toBe(true);
    screen.getByText("16,001 characters. 16,000 is the most.");
  });

  it("tries again with the same id and the same text, also after the page was gone", async () => {
    const { told, reply, arrived } = session(down);
    await enter();
    say("Are you there?");
    await home();
    within(await notYet()).getByText(GOES);
    const before = told.length;
    again();
    await waitFor(() => expect(told.length).toBeGreaterThan(before));
    await within(await notYet()).findByText(GOES);
    await open();
    await screen.findByText(GOES);
    expect(onTheWay()!.textContent).not.toContain("Not sent.");
    closed();
    await reopen();
    await screen.findByText(GOES);
    reply(() => sent);
    again();
    // Trying again is sending, so that leaves too.
    await home();
    await waitFor(() => expect(screen.queryByRole("region", { name: /^Not sent/ })).toBeNull());
    expect(new Set(told.map((t) => `${t.id} ${t.text}`)).size).toBe(1);
    await open();
    // The first try did arrive, so there is one message.
    arrived(told[0]!.id, "Are you there?");
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(onTheWay()).toBeNull());
  });

  it("asks how it went when the page was gone before the answer, and goes again when it did not arrive", async () => {
    const { told, reply } = session(() => new Promise(() => {}));
    await enter();
    say("Are you there?");
    await home();
    reply(() => sent);
    closed();
    await reopen();
    await waitFor(() => expect(told).toHaveLength(2));
    expect(told[1]).toEqual(told[0]);
  });

  it("says why it was refused, and can let it go", async () => {
    session(() => refuse(503, "unavailable", "The bot can't take messages right now. Try again in a moment."));
    await enter();
    say("Go on");
    await home();
    await open();
    await screen.findByText(/The bot can't take messages right now/);
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(onTheWay()).toBeNull();
    await reopen();
    expect(onTheWay()).toBeNull();
  });

  it("asks right here when it may hold a secret", async () => {
    const { told, arrived, reply } = session(() => held);
    await enter();
    say("Use abc123");
    await home();
    const card = within(await notSent());
    card.getByText(asked.text);
    expect(card.getByRole("group", { name: "What is it?" })).toBeTruthy();
    expect(noteText()).toContain(`Not sent to ${TALK.title}`);
    await open();
    await screen.findByText(asked.text);
    reply(() => sent);
    fireEvent.click(screen.getByRole("button", { name: "It is a secret" }));
    const { id } = told[0]!;
    expect(told[1]).toEqual({ path: `sends/${id}/answer`, id: expect.stringMatching(/^[0-9a-f]{32}$/), hold: "h-1", choice: "secret" });
    await waitFor(() => expect(screen.queryByText(asked.text)).toBeNull());
    expect(onTheWay()!.textContent).toContain("Sent");
    // And then the log has it without the secret.
    arrived(id, "Use [hidden]");
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(onTheWay()).toBeNull());
    expect(JSON.stringify(localStorage)).not.toContain("abc123");
  });

  it("no longer says that it was not sent once the answer let it through", async () => {
    const { reply } = session(() => held);
    await enter();
    say("Use abc123");
    await home();
    const card = within(await notSent());
    await waitFor(() => expect(noteText()).toContain(`Not sent to ${TALK.title}`));
    reply(() => sent);
    fireEvent.click(card.getByRole("button", { name: "Not a secret" }));
    await waitFor(() => expect(noteText()).toContain(`Sent to ${TALK.title}`));
    expect(noteText()).not.toContain(`Not sent to ${TALK.title}`);
  });

  it("goes on to the next question, and says it when an answer did not count", async () => {
    const { told, reply } = session(() => held);
    await enter();
    say("Use abc123 and def456");
    await home();
    await open();
    const answer = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
    await screen.findByText(asked.text);
    // Nobody knows whether this one came through, so another try is the same tap.
    reply(down);
    answer("Not a secret");
    await screen.findByText(UNKNOWN);
    const next: HoldQuestion = { hold: "h-2", text: "And this other one?", choices: ["secret", "not_secret", "private_key"] };
    reply(() => ({ body: { state: "held", at: null, question: next } }));
    answer("Not a secret");
    await screen.findByText(next.text);
    expect(told[2]).toEqual(told[1]);
    expect(screen.queryByText(asked.text)).toBeNull();
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    reply(() => refuse(409, "stale", "That question is answered already, or it waited too long."));
    answer("It is a private key");
    await screen.findByText(/^That question is answered already/);
    expect(told[3]).toMatchObject({ hold: "h-2", choice: "private_key" });
    expect(told[3]!.id).not.toBe(told[2]!.id);
  });

  it("takes the question away when it turns out to be answered in Discord", async () => {
    const { reply, became } = session(() => held);
    await enter();
    say("Use abc123");
    await home();
    await open();
    await screen.findByText(asked.text);
    became({ body: { state: "sent", at: NOW, thread_id: TALK.id } });
    reply(() => refuse(409, "stale", "That question is answered already, or it waited too long."));
    fireEvent.click(screen.getByRole("button", { name: "Not a secret" }));
    await waitFor(() => expect(screen.queryByText(asked.text)).toBeNull());
    expect(onTheWay()!.textContent).toContain("Sent");
  });

  it("finds out what happened to it somewhere else", async () => {
    const { became } = session(() => held);
    await enter();
    say("Use abc123");
    await home();
    within(await notSent()).getByText(asked.text);
    const look = () => {
      goTo(repoHref(BUSY_REPO));
      return screen.findByRole("heading", { level: 1, name: BUSY_REPO }).then(() => goTo(homeHref())).then(home);
    };
    became(null);
    await look();
    await screen.findByText(LET_GO);
    // Sent again it is held again, and this time it was let through.
    again();
    await screen.findByText(asked.text);
    became({ body: { state: "sent", at: NOW, thread_id: TALK.id } });
    await look();
    await waitFor(() => expect(screen.queryByRole("region", { name: "Not sent" })).toBeNull());
    await open();
    expect(onTheWay()!.textContent).toContain("Sent");
  });

  it("finds out that it did arrive when no answer came", async () => {
    const { told, became } = session(down);
    await enter();
    say("Are you there?");
    became({ body: { state: "sent", at: NOW, thread_id: TALK.id } });
    await home();
    await waitFor(() => expect(calls.at(-1)!.path.startsWith("sends/") || told.length > 0).toBe(true));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Not sent" })).toBeNull());
    await waitFor(() => expect(screen.getByRole("button", { name: /^\d+ working/ })).toBeTruthy());
    expect(told).toHaveLength(1);
  });

  it("does not ask about one the bot said no to", async () => {
    session(() => refuse(503, "unavailable", "The bot can't take messages right now. Try again in a moment."));
    await enter();
    say("Go on");
    await home();
    await notSent();
    expect(calls.filter((c) => c.path.startsWith("sends/"))).toEqual([]);
  });

  it("shows the session as working before the bot says so", async () => {
    session();
    await enter();
    goTo(homeHref());
    await home();
    const line = () => screen.getByRole("button", { name: /^\d+ working/ });
    const working = () => Number.parseInt(line().textContent!, 10);
    const before = working();
    expect(line().closest("section")!.textContent).not.toContain(TALK.title);
    await open();
    say("Go on");
    await home();
    expect(working()).toBe(before + 1);
    fireEvent.click(line());
    expect(line().closest("section")!.textContent).toContain(TALK.title);
  });

  it("goes home when nothing was open before it", async () => {
    session();
    history.replaceState({ at: 0, from: null }, "", threadHref(TALK.id));
    const { data, login } = paired();
    render(
      <DataContext value={data}>
        <LoginContext value={login}>
          <App />
        </LoginContext>
      </DataContext>,
    );
    await screen.findByText("First answer.");
    say("Go on");
    await home();
    expect(window.location.hash).toBe(homeHref());
  });

  it("goes home on a computer, and not to the session that was open before", async () => {
    computer();
    session();
    start(threadHref(MAIN_THREAD), paired());
    await screen.findAllByRole("heading", { level: 1 });
    await open();
    say("Go on");
    await screen.findByRole("heading", { level: 1, name: "Home" });
    expect(window.location.hash).toBe(homeHref());
    expect(noteText()).toContain(`Sent to ${TALK.title}`);
  });

  it("has a note with the way back, that goes by itself", async () => {
    session();
    await enter();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      say("Go on");
      await home();
      expect(noteText()).toContain(`Sent to ${TALK.title}`);
      const link = () => screen.queryAllByRole("link", { name: "Open" });
      expect(link().map((a) => a.getAttribute("href"))).toEqual([threadHref(TALK.id)]);
      // As long as one with Undo: there is something to tap on it that is only here.
      expect(screen.getByRole("link", { name: /^Next: / })).toBeTruthy();
      await act(() => vi.advanceTimersByTimeAsync(9_000));
      expect(link()).toHaveLength(1);
      await act(() => vi.advanceTimersByTimeAsync(1_500));
      expect(link()).toHaveLength(0);
      expect(noteText()).not.toContain(`Sent to ${TALK.title}`);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not keep what arrived on this device", async () => {
    session();
    const old = (to: string, ago: number, state: string) =>
      localStorage.setItem(`own-app:unsent:${to}`, JSON.stringify([
        { id: `id-of-${to}`, title: "Another one", repo: "harbor", text: "Words", at: Date.now() - ago, state, problem: null },
      ]));
    old("901", 11 * 60_000, "sent");
    old("902", 60_000, "sent");
    old("903", 11 * 60_000, "failed");
    const kept = () => Object.keys(localStorage).filter((key) => key.startsWith("own-app:unsent:")).map((key) => key.slice(-3)).sort();
    const client = paired();
    expect(kept()).toEqual(["902", "903"]);
    old("901", 11 * 60_000, "sent");
    await enter(client);
    say("Go on");
    await waitFor(() => expect(kept()).toEqual(["902", "903", TALK.id.slice(-3)].sort()));
  });

  it("keeps it when this device was forgotten, for when it is let in again", async () => {
    const { told, reply } = session(() => refuse(401, "unauthorized", "This device is not paired."));
    await enter();
    say("Still here");
    await screen.findByRole("heading", { name: "Connect this device" });
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(document.body.textContent).not.toContain("Still here");
    reply((path) => (path === "pair" ? { body: { token: TOKEN, name: "Phone" } } : sent));
    fireEvent.change(codeField(), { target: { value: CODE } });
    connect();
    await home();
    within(await notSent()).getByText("Still here");
    await open();
    expect(onTheWay()!.textContent).toContain("Still here");
    expect(onTheWay()!.textContent).toContain("Not sent. This device was not connected any more.");
    again();
    await waitFor(() => expect(told.filter((t) => t.text === "Still here")).toHaveLength(2));
    expect(new Set(told.filter((t) => t.text).map((t) => t.id)).size).toBe(1);
  });

  it("works in a browser that keeps nothing", async () => {
    const client = paired();
    session(down);
    const full = () => {
      throw new DOMException("full", "QuotaExceededError");
    };
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(full);
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(full);
    try {
      await enter(client);
      say("Go on");
      await home();
      await open();
      expect(field().value).toBe("");
      await screen.findByText(GOES);
      expect(onTheWay()!.textContent).toContain("Go on");
      goTo(homeHref());
      fireEvent.click(within(await notYet()).getByRole("button", { name: "Remove" }));
      expect(screen.queryByRole("region", { name: /^Not sent/ })).toBeNull();
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("copes with anything in that storage", async () => {
    session();
    localStorage.setItem(`own-app:unsent:${TALK.id}`, '[1, null, {"id": 5}, {"id": "a", "text": "x", "at": 1, "state": "odd"}]');
    await enter();
    expect(onTheWay()).toBeNull();
    cleanup();
    localStorage.setItem(`own-app:unsent:${TALK.id}`, "{no");
    await enter();
    say("Go on");
    await home();
    await open();
    await waitFor(() => expect(onTheWay()!.textContent).toContain("Sent"));
  });

  it("has a text box above an old page's notice, and nothing for a thread that does not exist", async () => {
    session();
    await enter();
    handler = down;
    act(() => void window.dispatchEvent(new Event("online")));
    const notice = await screen.findByText(/This is from earlier/);
    expect(notice.closest("footer")!.contains(field())).toBe(true);
    expect(screen.getAllByText(/This is from earlier/)).toHaveLength(1);
    cleanup();
    handler = usual;
    start(threadHref("404"));
    await screen.findByText("This thread does not exist");
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});

describe("starting a session from a Live page", () => {
  const ROW = { card: "stations", row: "station-1" };
  const started: Answer = { status: 201, body: { state: "sent", at: NOW, thread_id: TALK.id } };
  /** A bot whose project has a Live page, or has nothing to show yet. */
  function project(answer: () => Answer | Promise<Answer>, name = RESULTS_REPO) {
    const bot = session(answer);
    const before = handler;
    handler = async (path, init) => {
      const [, row] = /^repos\/[^/]+\/live\/stations\/(.+)$/.exec(path) ?? [];
      if (row) return { body: await fixtureData.liveRow(name, { card: "stations", row }) };
      if (path === `repos/${name}`) return { body: await fixtureData.repo(name) };
      return before(path, init);
    };
    return bot;
  }
  const LIVE = liveHref(RESULTS_REPO);
  /** From the project's Live page, which is where leaving leads to. */
  async function ask(href: string, title: string, from = LIVE) {
    start(from, paired());
    await screen.findByRole("navigation", { name: "Parts of this project" });
    goTo(href);
    await screen.findByRole("heading", { level: 1, name: title });
    await screen.findByRole("textbox");
  }

  it("asks about a row, and leads back to where that was", async () => {
    const { told, arrived } = project(() => started);
    await ask(askHref(RESULTS_REPO, ROW), "Ask about this");
    expect(document.querySelector("main")!.textContent).toContain("This starts a session about Gull Point, from Stations.");
    say("Why is it off?");
    await waitFor(() => expect(window.location.hash).toBe(LIVE));
    await waitFor(() => expect(noteText()).toContain(`Started a session in ${RESULTS_REPO}`));
    expect(told).toEqual([{
      path: `repos/${RESULTS_REPO}/sessions`, id: expect.stringMatching(/^[0-9a-f]{32}$/), text: "Why is it off?", about: { kind: "row", ...ROW },
    }]);
    const link = screen.getByRole("link", { name: "Open" });
    expect(link.getAttribute("href")).toBe(threadHref(TALK.id));
    await open();
    // Still there until the thread has it.
    expect(onTheWay()!.textContent).toContain("Why is it off?");
    arrived(told[0]!.id, "Why is it off?");
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(onTheWay()).toBeNull());
    // It is off the screen a moment before it is out of storage.
    await waitFor(() => expect(Object.keys(localStorage)).toEqual([KEY]));
  });

  it("sets up Live with words that are there already, and that you can change", async () => {
    const { told } = project(() => started, BUSY_REPO);
    await ask(askHref(BUSY_REPO), "Set up Live", liveHref(BUSY_REPO));
    expect(field().value).toContain("Set up Live for this project");
    say(`${field().value} The berths first.`);
    await waitFor(() => expect(told).toHaveLength(1));
    expect(told[0]).toMatchObject({ path: `repos/${BUSY_REPO}/sessions`, about: { kind: "page" }, text: expect.stringMatching(/The berths first\.$/) });
    await waitFor(() => expect(window.location.hash).toBe(liveHref(BUSY_REPO)));
  });

  it("keeps what you wrote when it did not arrive, and starts no second session for it", async () => {
    const { told, reply } = project(() => refuse(503, "unavailable", "The bot can't take messages right now. Try again in a moment."));
    await ask(askHref(RESULTS_REPO), "Ask for something else");
    say("Show the tides of next week");
    await waitFor(() => expect(window.location.hash).toBe(LIVE));
    await waitFor(() => expect(noteText()).toContain(`Not sent, for a session in ${RESULTS_REPO}`));
    goTo(screen.getByRole("link", { name: "Open" }).getAttribute("href")!);
    await screen.findByText(/The bot can't take messages right now/);
    expect(onTheWay()!.textContent).toContain("Not sent.");
    expect(window.location.hash).toBe(askHref(RESULTS_REPO));
    reply(down);
    again();
    await waitFor(() => expect(told).toHaveLength(2));
    await waitFor(() => expect(window.location.hash).toBe(LIVE));
    cleanup();
    // On top of the project's sessions too, and named after what it is for.
    start(repoHref(RESULTS_REPO), createClient(createDevice()));
    const row = within(await notYet());
    row.getByText(GOES);
    row.getByRole("heading", { name: "New session" });
    reply(() => started);
    again();
    await waitFor(() => expect(screen.queryByRole("region", { name: /^Not sent/ })).toBeNull());
    expect(new Set(told.map((t) => t.id)).size).toBe(1);
    await waitFor(() => expect(noteText()).toContain(`Started a session in ${RESULTS_REPO}`));
  });

  it("asks about it in the new session when it may hold a secret", async () => {
    project(() => ({ body: { state: "held", at: null, thread_id: TALK.id, question: asked } }));
    await ask(askHref(RESULTS_REPO), "Ask for something else");
    say("Use abc123");
    await waitFor(() => expect(noteText()).toContain(`Not sent, for a session in ${RESULTS_REPO}`));
    expect(screen.getByRole("link", { name: "Open" }).getAttribute("href")).toBe(threadHref(TALK.id));
    await open();
    await screen.findByText(asked.text);
    expect(screen.getByRole("button", { name: "Not a secret" })).toBeTruthy();
  });

  it("does not take you along when you went somewhere else meanwhile", async () => {
    let answer: (a: Answer) => void = () => {};
    project(() => new Promise((done) => (answer = done)));
    await ask(askHref(RESULTS_REPO), "Ask for something else");
    say("Show the tides of next week");
    await waitFor(() => expect(window.location.hash).toBe(LIVE));
    goTo(homeHref());
    await home();
    await act(async () => answer(started));
    expect(window.location.hash).toBe(homeHref());
  });

  it("keeps what you were writing, per thing it is about", async () => {
    project(() => started);
    await ask(askHref(RESULTS_REPO, ROW), "Ask about this");
    write("Why");
    cleanup();
    await ask(askHref(RESULTS_REPO), "Ask for something else");
    expect(field().value).toBe("");
    cleanup();
    await ask(askHref(RESULTS_REPO, ROW), "Ask about this");
    expect(field().value).toBe("Why");
  });
});

describe("starting a session in any project", () => {
  const started: Answer = { status: 201, body: { state: "sent", at: NOW, thread_id: TALK.id } };
  const NEW = newHref(BUSY_REPO);
  const id = expect.stringMatching(/^[0-9a-f]{32}$/);
  const row = () => within(screen.getByRole("list", { name: "Settings" }));
  const shown = () => row().getAllByRole("button").map((button) => button.textContent);
  const choose = (setting: string, value: string) => {
    fireEvent.click(row().getByRole("button", { name: new RegExp(`^${setting}(?!l)`) }));
    fireEvent.click(within(screen.getByRole("group", { name: setting })).getByRole("button", { name: value }));
  };
  /** From the project's page, which is where leaving leads to. */
  async function enterNew() {
    start(repoHref(BUSY_REPO), paired());
    fireEvent.click(await screen.findByRole("link", { name: "New session" }));
    await screen.findByRole("heading", { level: 1, name: "New session" });
    await screen.findByRole("textbox");
  }

  it("is a tap on Home and then a project, what you worked on last first and the hidden ones last", async () => {
    session(() => started);
    start(homeHref(), paired());
    await home();
    fireEvent.click(screen.getByRole("button", { name: "New session" }));
    const sheet = within(screen.getByRole("dialog", { name: "New session" }));
    const names = () => within(sheet.getByRole("list")).queryAllByRole("link").map((link) => link.textContent);
    const { repos } = busyHome;
    expect(names()).toHaveLength(repos.length);
    const hiddenOnes = repos.filter((repo) => repo.hidden).map((repo) => repo.name);
    expect(names().slice(-hiddenOnes.length).sort()).toEqual([...hiddenOnes].sort());
    expect(sheet.getAllByText("Hidden")).toHaveLength(hiddenOnes.length);
    const latest = repos.filter((r) => !r.hidden).sort((a, b) => (b.last_activity_at ?? 0) - (a.last_activity_at ?? 0))[0]!;
    expect(names()[0]).toBe(latest.name);
    const search = sheet.getByRole("searchbox", { name: "Search projects" });
    fireEvent.change(search, { target: { value: "nothing like it" } });
    expect(names()).toEqual([]);
    expect(sheet.getByRole("status").textContent).toBe("No project has that in its name");
    fireEvent.change(search, { target: { value: "HARB" } });
    expect(names()).toEqual([BUSY_REPO]);
    expect(sheet.getByRole("link", { name: BUSY_REPO }).getAttribute("href")).toBe(NEW);
    expect(sheet.getByRole("link", { name: "Add a project" }).getAttribute("href")).toBe("#/add");
    fireEvent.submit(search.closest("form")!);
    await screen.findByRole("heading", { level: 1, name: "New session" });
    expect(window.location.hash).toBe(NEW);
  });

  it("sends only your words, and opens the thread it made", async () => {
    const { told, arrived } = session(() => started);
    await enterNew();
    expect(shown()).toEqual(["ModePlan, default", "EffortHigh, default", "ModelDefault"]);
    say("Count the berths");
    await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
    expect(told).toEqual([{ path: `repos/${BUSY_REPO}/sessions`, id, text: "Count the berths", about: { kind: "new" } }]);
    await screen.findByText("First answer.");
    expect(onTheWay()!.textContent).toContain("Count the berths");
    // You are where it went, so nobody has to say so.
    expect(noteText().join()).not.toContain("Started a session");
    arrived(told[0]!.id, "Count the berths");
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(Object.keys(localStorage)).toEqual([KEY]));
    // Back leads to the project and not to an empty screen.
    act(() => window.history.back());
    await screen.findByRole("heading", { level: 1, name: BUSY_REPO });
  });

  it("gives it what you chose, once", async () => {
    const { told } = session(() => started);
    await enterNew();
    choose("Mode", "Build");
    choose("Effort", "Extra High");
    choose("Model", "Opus");
    expect(shown()).toEqual(["ModeBuild", "EffortExtra High", "ModelOpus"]);
    choose("Model", "Default");
    say("Go");
    await waitFor(() => expect(told).toHaveLength(1));
    expect(told[0]).toEqual({ path: `repos/${BUSY_REPO}/sessions`, id, text: "Go", about: { kind: "new" }, mode: "build", effort: "xhigh" });
    await screen.findByText("First answer.");
    cleanup();
    await enterNew();
    expect(shown()).toEqual(["ModePlan, default", "EffortHigh, default", "ModelDefault"]);
  });

  it("keeps your words and choices per project, until you send them", async () => {
    session(() => started);
    await enterNew();
    write("Half a thought");
    choose("Effort", "Max");
    cleanup();
    const before = handler;
    handler = (path, init) => (path === `repos/${LONG_REPO}` ? { body: repoPage(LONG_REPO) } : before(path, init));
    start(newHref(LONG_REPO), paired());
    await screen.findByRole("textbox");
    expect(field().value).toBe("");
    expect(shown()).toContain("EffortHigh, default");
    cleanup();
    await enterNew();
    expect(field().value).toBe("Half a thought");
    expect(shown()).toContain("EffortMax");
  });

  it("opens the session that started by itself", async () => {
    const { told, reply } = session(down);
    await enterNew();
    say("Go");
    await screen.findByText(GOES);
    reply(() => started);
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
    expect(new Set(told.map(({ id }) => id)).size).toBe(1);
  });

  it("stays when it did not arrive, and asks for the same with another try", async () => {
    const { told, reply } = session(down);
    await enterNew();
    choose("Mode", "Build");
    say("Go");
    await screen.findByText(GOES);
    expect(window.location.hash).toBe(NEW);
    // What you choose now is for the next one.
    choose("Mode", "Explore");
    reply(() => started);
    again();
    await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
    for (const one of told) expect(one).toEqual(told[0]);
    expect(told[0]).toMatchObject({ mode: "build" });
  });

  it("does not take you along when you went somewhere else meanwhile", async () => {
    let answer: (a: Answer) => void = () => {};
    session(() => new Promise((done) => (answer = done)));
    await enterNew();
    say("Go");
    goTo(homeHref());
    await home();
    await act(async () => answer(started));
    expect(window.location.hash).toBe(homeHref());
    await waitFor(() => expect(noteText()).toContain(`Started a session in ${BUSY_REPO}`));
    expect(screen.getByRole("link", { name: "Open" }).getAttribute("href")).toBe(threadHref(TALK.id));
  });

  it.each(["stays open", "is opened again"])("says that nobody let a held one through, on a page that %s", async (page) => {
    const { told, became, reply } = session(() => ({ body: { state: "held", at: null, thread_id: TALK.id } }));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await enterNew();
      choose("Mode", "Build");
      say("Use abc123");
      await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
      await screen.findByText(/This may hold a secret, so it was not sent yet/);
      // Ten minutes later the bot has let it go.
      became(null);
      if (page === "stays open") {
        expect(screen.queryByText(LET_GO)).toBeNull();
        await act(() => vi.advanceTimersByTimeAsync(6_000));
      } else {
        cleanup();
        start(threadHref(TALK.id), createClient(createDevice()));
      }
      await screen.findByText(LET_GO);
    } finally {
      vi.useRealTimers();
    }
    expect(onTheWay()!.textContent).toContain("Use abc123");
    // The thread is there and has its settings, so now it is a message like any other.
    reply(() => sent);
    again();
    await waitFor(() => expect(told).toHaveLength(2));
    expect(told[1]).toEqual({ path: `threads/${TALK.id}/messages`, id: told[0]!.id, text: "Use abc123" });
  });

  it("says so when there is no such project, or the bot does not know it any more", async () => {
    session();
    start(newHref("nope"), paired());
    await screen.findByText("This project does not exist");
    cleanup();
    const before = handler;
    handler = (path, init) => (path === `repos/${BUSY_REPO}` ? { body: { ...repoPage(BUSY_REPO), settings: null } } : before(path, init));
    start(NEW, paired());
    await screen.findByText("No session can start here");
    expect(screen.queryByRole("textbox")).toBeNull();
    cleanup();
    start(repoHref(BUSY_REPO), paired());
    await screen.findByRole("heading", { level: 1, name: BUSY_REPO });
    expect(screen.queryByRole("link", { name: "New session" })).toBeNull();
  });
});

describe("what a session is set to", () => {
  const path = `threads/${TALK.id}/settings`;
  const id = expect.stringMatching(/^[0-9a-f]{32}$/);
  const option = (group: string, name: string) =>
    within(screen.getByRole("group", { name: group })).getByRole<HTMLButtonElement>("button", { name });
  const on = (group: string) =>
    within(screen.getByRole("group", { name: group })).getByRole("button", { pressed: true }).textContent;
  async function sheet() {
    await enter();
    fireEvent.click(screen.getByRole("button", { name: "Settings of this session" }));
    return screen.getByRole("dialog", { name: "Settings" });
  }

  it("changes with a tap, before the bot has said so", async () => {
    let answer: (a: Answer) => void = () => {};
    const { told, says } = session(() => new Promise((done) => (answer = done)));
    says({ settings: settings({ effort: "low" }) });
    expect((await sheet()).textContent).toContain("From the next message in this session");
    expect([on("Mode"), on("Effort"), on("Model")]).toEqual(["Plan, default", "Low", "Default"]);
    fireEvent.click(option("Effort", "Max"));
    expect(on("Effort")).toBe("Max");
    await waitFor(() => expect(told).toEqual([{ path, id, effort: "max" }]));
    says({ settings: settings({ effort: "max" }) });
    await act(async () => answer(sent));
    expect(on("Effort")).toBe("Max");
    // Set somewhere else after that, so the page is right again.
    says({ settings: settings({ effort: "medium" }) });
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(on("Effort")).toBe("Medium"));
  });

  it("goes back to the default with a tap on it", async () => {
    const { told, says } = session();
    says({ settings: settings({ mode: "build" }) });
    await sheet();
    // Nothing to do for the one it has.
    fireEvent.click(option("Mode", "Build"));
    fireEvent.click(option("Mode", "Plan, default"));
    await waitFor(() => expect(told).toEqual([{ path, id, mode: null }]));
  });

  it("puts back what the bot does not take, and says why", async () => {
    session(() => refuse(503, "unavailable", "The bot can't take messages right now. Try again in a moment."));
    await sheet();
    fireEvent.click(option("Model", "Opus"));
    expect(on("Model")).toBe("Opus");
    await screen.findByText("Not changed. The bot can't take messages right now. Try again in a moment.");
    expect(on("Model")).toBe("Default");
  });

  it("sends quick taps one after the other, so the last one stays", async () => {
    const answers: ((a: Answer) => void)[] = [];
    const { told } = session(() => new Promise((done) => void answers.push(done)));
    await sheet();
    fireEvent.click(option("Effort", "Low"));
    fireEvent.click(option("Effort", "Max"));
    await waitFor(() => expect(answers).toHaveLength(1));
    expect(on("Effort")).toBe("Max");
    await act(async () => answers[0]!(sent));
    await waitFor(() => expect(answers).toHaveLength(2));
    expect(on("Effort")).toBe("Max");
    expect(told.map((t) => (t as { effort?: string }).effort)).toEqual(["low", "max"]);
    await act(async () => answers[1]!(sent));
  });

  it("holds from the next message while it works", async () => {
    const { says } = session();
    says({ live: { ...busyHome.running[0]!, thread_id: TALK.id } });
    expect((await sheet()).textContent).toContain("From the next message. What runs now goes on as it is.");
  });
});

describe("a question with answers to tap", () => {
  const OUT_OF_DATE = "That choice is out of date: the conversation moved on.";
  const buttons = ["Blue", "Green"].map((label, n) => [{ label, data: `choice:q-1:${n}` }]);
  const asks = (answer?: Parameters<typeof session>[0]) => {
    const it = session(answer);
    it.r.add(3, "result", "Which colour?", { status: "completed", buttons }, { msg: 9, run: "q-1" });
    return it;
  };
  const choice = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });

  it("sends the tap once, and then shows the pick", async () => {
    let answer: (a: Answer) => void = () => {};
    const { told, r } = asks(() => new Promise((done) => (answer = done)));
    await enter();
    fireEvent.click(choice("Green"));
    fireEvent.click(choice("Green"));
    fireEvent.click(choice("Blue"));
    expect(choice("Blue").disabled).toBe(true);
    expect(told).toEqual([{ path: `threads/${TALK.id}/choice`, id: expect.stringMatching(/^[0-9a-f]{32}$/), button: "choice:q-1:1" }]);
    r.add(1, "buttons_removed", "", { prefix: "choice:q-1:" }, { msg: 9 });
    r.add(0, "tap", "Green", { callback: "choice:q-1:1", label: "Green" }, { ...you, source: "choice_tap", msg: 9 });
    // Not before the bot said yes.
    expect(window.location.hash).toBe(threadHref(TALK.id));
    await act(async () => answer(sent));
    await home();
    expect(window.location.hash).toBe(homeHref());
    expect(noteText()).toContain(`Sent to ${TALK.title}`);
    await open();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Blue" })).toBeNull());
    expect(told).toHaveLength(1);
  });

  it("says that it is out of date, and offers it no more", async () => {
    const { told } = asks(() => refuse(409, "stale", OUT_OF_DATE));
    await enter();
    fireEvent.click(choice("Blue"));
    await screen.findByText(OUT_OF_DATE);
    fireEvent.click(choice("Green"));
    expect(told).toHaveLength(1);
    // You stay to see why.
    expect(window.location.hash).toBe(threadHref(TALK.id));
    expect(noteText()).not.toContain(`Sent to ${TALK.title}`);
  });

  it("can be tapped again when no answer came, as the same tap", async () => {
    const { told, reply } = asks(down);
    await enter();
    fireEvent.click(choice("Blue"));
    await screen.findByText(UNKNOWN);
    reply(() => sent);
    fireEvent.click(choice("Blue"));
    await home();
    expect(told).toHaveLength(2);
    expect(told[1]).toEqual(told[0]);
  });

  it("is what its row on the home page leads to, also when one of a family asks", async () => {
    const asker = busyHome.waiting.find((w) => w.kind === "choice_pick")!;
    const { parent, active } = busyHome.families[0]!;
    for (const thread of [TALK, active.find((t) => t.id !== parent.id)!]) {
      const waiting = [{ ...asker, thread_id: thread.id, title: thread.title, repo: thread.repo }];
      const threads = thread === TALK ? [TALK] : [];
      handler = (path, init) => (path === "home" ? { body: { ...busyHome, threads, waiting } } : usual(path, init));
      start(homeHref(), paired());
      const list = within((await home()).closest("section")!);
      const link = list.getByRole("link", { name: thread.title });
      expect(link.getAttribute("href")).toBe(threadHref(thread.id));
      expect(list.getByText(new RegExp(asker.detail.slice(0, 20)))).toBeTruthy();
      expect(list.queryByText(`from ${parent.title}`, { exact: false }) !== null).toBe(thread !== TALK);
      cleanup();
    }
  });
});

describe("merge, discard and stop", () => {
  const STALE = "This branch can't be merged or discarded right now. Nothing was done.";
  const OVER = "That run is already over. Nothing was stopped.";
  const branch: BranchAction = { instance_id: "t-90", name: "work/t-90", into: "main", busy: false };
  const offer = (change: Partial<BranchAction> = {}) => ({ actions: { ...NO_ACTIONS, branch: { ...branch, ...change } } });
  const nothing = { actions: NO_ACTIONS };
  const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
  const noButton = (name: string) => expect(screen.queryByRole("button", { name })).toBeNull();
  const tap = (name: string) => fireEvent.click(button(name));
  const card = () => screen.getByRole("region", { name: "Branch" });
  const noCard = () => waitFor(() => expect(screen.queryByRole("region", { name: "Branch" })).toBeNull());
  const says = (words: string) => waitFor(() => expect(card().textContent).toContain(words));
  /** Asks for the page again, like a phone that is back on the network. */
  const news = () => act(async () => void window.dispatchEvent(new Event("online")));
  const later = () => {
    let answer: (a: Answer) => void = () => {};
    return { reply: () => new Promise<Answer>((done) => (answer = done)), answer: (a: Answer) => act(async () => answer(a)) };
  };
  const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;
  const path = `threads/${TALK.id}/action`;

  it("merges with one tap, and says so until it is done", async () => {
    const wait = later();
    const it = session(wait.reply);
    it.says(offer());
    await enter();
    expect(card().textContent).toContain("work/t-90");
    expect(card().textContent).toContain("main");
    expect(within(card()).queryByRole("link")).toBeNull();
    const place = card();
    tap("Merge");
    expect(it.told).toEqual([{ path, id: ID, action: "merge", target: "t-90", message_id: null }]);
    await says("Asking to merge: work/t-90");
    // It is still the same card, and what was tapped is gone from it.
    expect(document.activeElement).toBe(place);
    expect(card()).toBe(place);
    noButton("Merge");
    noButton("Discard");
    it.says(offer({ busy: true }));
    await wait.answer(sent);
    await says("Merging: work/t-90");
    await news();
    await says("Merging: work/t-90");
    it.r.add(0, "message", "It is on main now.", {}, { msg: 20 });
    it.says(nothing);
    await news();
    await screen.findByText("It is on main now.");
    await noCard();
    expect(it.told).toHaveLength(1);
  });

  it("asks once more before it discards", async () => {
    const it = session();
    it.says(offer());
    await enter();
    tap("Discard");
    const question = screen.getByRole("group", { name: /^Discard this work\? That deletes work\/t-90/ });
    expect(document.activeElement).toBe(button("Cancel"));
    noButton("Merge");
    tap("Cancel");
    expect(question.isConnected).toBe(false);
    expect(document.activeElement).toBe(button("Discard"));
    expect(it.told).toEqual([]);
    tap("Discard");
    it.says(offer({ busy: true }));
    tap("Discard the work");
    expect(document.activeElement).toBe(card());
    await says("Discarding: work/t-90");
    expect(it.told).toEqual([{ path, id: ID, action: "discard", target: "t-90", message_id: null }]);
    it.says(nothing);
    await news();
    await noCard();
  });

  it("does not go on asking about another branch", async () => {
    const it = session();
    it.says(offer());
    await enter();
    tap("Discard");
    it.says(offer({ instance_id: "t-91", name: "work/t-91" }));
    await news();
    await says("work/t-91");
    noButton("Discard the work");
    expect(button("Merge")).toBeTruthy();
    expect(it.told).toEqual([]);
  });

  it("offers it again when it did not go through, as a new tap", async () => {
    const it = session();
    it.says(offer());
    await enter();
    it.r.add(0, "message", "The merge did not go through.", {}, { msg: 20 });
    tap("Merge");
    await screen.findByText("The merge did not go through.");
    await waitFor(() => button("Merge"));
    it.says(offer({ busy: true }));
    tap("Merge");
    await says("Merging: work/t-90");
    expect(it.told).toHaveLength(2);
    expect(it.told[1]!.id).not.toBe(it.told[0]!.id);
  });

  it("says that it was too late, also when there is nothing left to tap", async () => {
    const it = session(() => refuse(409, "stale", STALE));
    it.says(offer());
    await enter();
    tap("Merge");
    await says(STALE);
    expect(button("Merge")).toBeTruthy();
    it.says(nothing);
    tap("Merge");
    await noCard();
    expect(screen.getByText(STALE).getAttribute("role")).toBe("status");
    // Until there is something else to do.
    it.says(offer({ instance_id: "t-91" }));
    await news();
    await waitFor(() => button("Merge"));
    expect(screen.queryByText(STALE)).toBeNull();
  });

  it("can be tapped again when no answer came, as the same tap", async () => {
    const it = session(down);
    it.says(offer());
    await enter();
    tap("Merge");
    await says(UNKNOWN);
    tap("Merge");
    await waitFor(() => expect(it.told).toHaveLength(2));
    expect(it.told[1]).toEqual(it.told[0]);
    await says(UNKNOWN);
    // It had arrived after all.
    it.says(offer({ busy: true }));
    await news();
    await says("It is being merged or discarded: work/t-90");
    expect(card().textContent).not.toContain(UNKNOWN);
  });

  it("shows what was started somewhere else, and offers nothing meanwhile", async () => {
    const it = session();
    it.says(offer({ busy: true }));
    await enter();
    await says("It is being merged or discarded: work/t-90");
    expect(within(card()).queryAllByRole("button")).toEqual([]);
    it.says(offer());
    await news();
    await waitFor(() => button("Merge"));
  });

  it("offers it again when nothing came of it for a while", async () => {
    let same = false;
    const it = session();
    it.says(offer());
    const normal = handler;
    handler = async (at, init) =>
      same && init.method !== "POST" ? { status: 304 } : { ...(await normal(at, init)), headers: { ETag: '"1"' } };
    await enter();
    same = true;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      tap("Merge");
      await says("Merging: work/t-90");
      await act(() => vi.advanceTimersByTimeAsync(15_000));
      noButton("Merge");
      await act(() => vi.advanceTimersByTimeAsync(6_000));
      tap("Merge");
      expect(it.told).toHaveLength(2);
      expect(it.told[1]!.id).not.toBe(it.told[0]!.id);
    } finally {
      vi.useRealTimers();
    }
  });

  it("goes by what the bot says, and never by an old card", async () => {
    const it = session();
    it.says({ thread: { ...TALK, state: "waiting" } });
    it.r.add(1, "message", "**Paused.**", { buttons: [[{ label: "Merge", data: "merge:t-90" }, { label: "Continue", data: "continue_autopilot:t-90" }]] }, { msg: 20 });
    await enter();
    expect(screen.queryByRole("region", { name: "Branch" })).toBeNull();
    noButton("Merge");
    noButton("Continue");
  });

  const run = { instance_id: "q-92", thread_id: TALK.id, title: TALK.title, repo: TALK.repo, headline: "Building", activity: "Edits a file", state: "running", started_at: NOW - 60 };
  const running = { live: run as NonNullable<ThreadResponse["live"]>, actions: { ...NO_ACTIONS, stop: "q-92" } };

  it("stops a run after a second tap", async () => {
    const wait = later();
    const it = session(wait.reply);
    it.says(running);
    await enter();
    tap("Stop");
    expect(screen.getByRole("group", { name: /^Stop this run\?/ })).toBeTruthy();
    expect(document.activeElement).toBe(button("Cancel"));
    tap("Cancel");
    expect(document.activeElement).toBe(button("Stop"));
    tap("Stop");
    tap("Stop the run");
    expect(it.told).toEqual([{ path, id: ID, action: "stop", target: "q-92", message_id: null }]);
    await screen.findByText("Asking to stop");
    noButton("Stop");
    await wait.answer(sent);
    await screen.findByText("Stopping");
    it.says({ live: null, ...nothing });
    await news();
    await waitFor(() => expect(screen.queryByText("Stopping")).toBeNull());
    noButton("Stop");
  });

  it("is in the panel of the run, also while that is closed", async () => {
    const it = session();
    await enter();
    it.r.add(1, "inbound", "Second question", {}, { ...you, msg: 30 });
    it.r.add(1, "progress", "Thinking", { state: "started" }, { msg: 31 });
    it.says(running);
    await news();
    const panel = await screen.findByRole("region", { name: "Steps" });
    const fold = within(panel).getAllByRole("button").find((b) => b.hasAttribute("aria-expanded"))!;
    fireEvent.click(fold);
    expect(fold.getAttribute("aria-expanded")).toBe("false");
    expect(within(panel).getByRole("button", { name: "Stop" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Stop" })).toHaveLength(1);
  });

  it("says that the run was over already", async () => {
    const it = session(() => refuse(409, "stale", OVER));
    it.says(running);
    await enter();
    tap("Stop");
    it.says({ live: null, ...nothing });
    tap("Stop the run");
    await screen.findByText(OVER);
    noButton("Stop");
    expect(screen.getAllByText(OVER)).toHaveLength(1);
  });

  it("offers no stop for what can't be stopped", async () => {
    const it = session();
    it.says({ ...running, actions: NO_ACTIONS });
    const container = await enter();
    expect(container.textContent).toContain("Edits a file");
    noButton("Stop");
  });

  it("is where the home page leads to", async () => {
    const waiting = busyHome.waiting.filter((w) => w.kind === "merge_held" || w.kind === "ready_to_merge").slice(0, 1);
    handler = (at, init) => (at === "home" ? { body: { ...busyHome, families: [], threads: [], waiting } } : usual(at, init));
    start(homeHref(), paired());
    const link = within((await home()).closest("section")!).getByRole("link", { name: waiting[0]!.title });
    expect(link.getAttribute("href")).toBe(threadHref(waiting[0]!.thread_id!));
  });
});

describe("on to the next one", () => {
  const next = () => screen.queryByRole("link", { name: /^Next: / });
  const groups = groupSessions(busyHome).inbox.flatMap(({ waiting }) => waiting.slice(0, 1));
  const [first, second] = groups;

  it("leads from what you sent to what is first in the inbox, and asks the bot nothing for it", async () => {
    session();
    await enter();
    say("Go on");
    await home();
    await waitFor(() => expect(next()!.textContent).toBe(`Next: ${first!.title}`));
    expect(next()!.getAttribute("href")).toBe(threadHref(first!.thread_id!));
    fireEvent.click(next()!);
    await waitFor(() => expect(window.location.hash).toBe(threadHref(first!.thread_id!)));
    expect(next()).toBeNull();
  });

  it("does not point to the page you are on already", async () => {
    session();
    await enter();
    say("Go on");
    await home();
    await waitFor(() => expect(next()).toBeTruthy());
    act(() => {
      window.location.hash = threadHref(first!.thread_id!);
    });
    await waitFor(() => expect(next()).toBeNull());
    expect(noteText().join(" ")).toContain(TALK.title);
  });

  it("is never the one that was just dealt with, and is it again after Undo", async () => {
    const it = session((_path, { threads: put, until }) => ({ body: { put, until, stayed: [] } }));
    start(homeHref(), paired());
    await home();
    const later = async (title: string) => {
      fireEvent.click(screen.getAllByRole("button", { name: `Later: ${title}` })[0]!);
      const [when] = laterOptions(NOW);
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: new RegExp(`^${when!.name}`) }));
      await waitFor(() => expect(next()).toBeTruthy());
    };
    await later(first!.title);
    expect(next()!.textContent).toBe(`Next: ${second!.title}`);
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(it.told).toHaveLength(2));
    expect(next()).toBeNull();
    await later(second!.title);
    expect(next()!.textContent).toBe(`Next: ${first!.title}`);
  });

  it("is not there when nothing else waits, and not on what did not work", async () => {
    session(() => refuse(400, "bad_request", "No."));
    const talk = handler;
    handler = (path, init) => (path === "home" ? { body: { ...busyHome, waiting: [], families: [] } } : talk(path, init));
    start(threadHref(TALK.id), paired());
    await screen.findByRole("heading", { level: 1 });
    say("Go on");
    await waitFor(() => expect(noteText()).toContain(`Not sent to ${TALK.title}`));
    expect(next()).toBeNull();
  });
});

describe("putting a session off", () => {
  const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;
  const path = "sessions/snooze";
  const threads = [TALK.id];
  const [hour] = laterOptions(NOW);
  const morning = laterOptions(NOW).at(-1)!;
  const inbox = { actions: { ...NO_ACTIONS, later: { until: null, when_short: false } } };
  const off = (until: number, when_short = false) => ({ actions: { ...NO_ACTIONS, later: { until, when_short } } });
  const puts = (_path: string, { threads: put, until }: Told): Answer => ({ body: { put, until, stayed: [] } });
  const sheet = () => screen.getByRole("dialog");
  const pick = (name: string) => fireEvent.click(within(sheet()).getByRole("button", { name: new RegExp(`^${name}`) }));
  const later = (title = TALK.title) => fireEvent.click(screen.getByRole("button", { name: `Later: ${title}` }));
  const undo = () => fireEvent.click(screen.getByRole("button", { name: "Undo" }));

  it("says when each one is, takes you back, and can be undone", async () => {
    const it = session(puts);
    it.says(inbox);
    await enter();
    expect(screen.queryByRole("dialog")).toBeNull();
    later();
    for (const { name, until } of laterOptions(NOW)) {
      const said = within(sheet()).getByRole("button", { name: new RegExp(`^${name}`) }).textContent;
      expect(said).toContain(backAt(until, NOW).replace(/^at /, ""));
    }
    expect(within(sheet()).queryByRole("button", { name: /^Back to inbox/ })).toBeNull();
    pick(morning.name);
    await home();
    expect(window.location.hash).toBe(homeHref());
    expect(it.told).toEqual([{ path, id: ID, threads, until: morning.until }]);
    expect(noteText()).toContain(`${TALK.title} comes back ${backAt(morning.until, NOW)}`);
    undo();
    await waitFor(() => expect(noteText()).toContain(`${TALK.title} is back in the inbox`));
    expect(it.told[1]).toEqual({ path, id: ID, threads, until: null });
    expect(it.told[1]!.id).not.toBe(it.told[0]!.id);
    // Undoing that is just doing it again.
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("is where you change it too, and undo then means the time it had", async () => {
    const it = session(puts);
    const before = NOW + 5 * 3600;
    it.says(off(before));
    await enter();
    later();
    expect(within(sheet()).getByRole("heading").textContent).toBe(`Snoozed, back ${backAt(before, NOW)}`);
    pick(hour!.name);
    await home();
    undo();
    await waitFor(() => expect(it.told).toHaveLength(2));
    expect(it.told.map(({ until }) => until)).toEqual([hour!.until, before]);
    await open();
    later();
    pick("Back to inbox");
    await waitFor(() => expect(it.told).toHaveLength(3));
    expect(it.told[2]!.until).toBeNull();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // You are not sent away from what you just took back.
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("says why it was refused, and stays", async () => {
    const RUNS = "It is working, so there is nothing to put off.";
    const it = session((_path, { until }) => ({ body: { put: [], until, stayed: [{ thread: TALK.id, title: TALK.title, why: "It is working" }] } }));
    it.says(inbox);
    await enter();
    later();
    pick(hour!.name);
    await within(sheet()).findByText(RUNS);
    expect(window.location.hash).toBe(threadHref(TALK.id));
    pick(hour!.name);
    await waitFor(() => expect(it.told).toHaveLength(2));
    // The bot said no to that tap, so this is another one.
    expect(it.told[1]!.id).not.toBe(it.told[0]!.id);
  });

  it("can be tapped again when no answer came, as the same tap", async () => {
    const it = session(down);
    it.says(inbox);
    await enter();
    later();
    pick(morning.name);
    await within(sheet()).findByText(UNKNOWN);
    it.reply(puts);
    pick(morning.name);
    await home();
    expect(it.told).toHaveLength(2);
    expect(it.told[1]).toEqual(it.told[0]);
  });

  it("can be until the list is short, or until a time of your own", async () => {
    const it = session(puts);
    it.says(inbox);
    const usually = handler;
    let left = SHORT_LIST + 2;
    handler = (path, init) => (path === "home" ? { body: { ...busyHome, inbox: left } } : usually(path, init));
    start(homeHref(), paired());
    await home();
    await open();
    later();
    pick("When my list is short");
    await home();
    expect(it.told).toEqual([{ path, id: ID, threads, until: expect.any(Number), when_short: true }]);
    // The clock goes on while the page opens, so on a busy machine it is a second or so later.
    const late = (it.told[0] as { until: number }).until - whenShort(NOW).until!;
    expect(late).toBeGreaterThanOrEqual(0);
    expect(late).toBeLessThan(10);
    expect(noteText()).toContain(`${TALK.title} comes back when your list is short`);

    // Moved to a time of its own, and with Undo it waits for the list again.
    it.says(off(NOW + 14 * 86_400, true));
    await open();
    later();
    expect(within(sheet()).getByRole("heading").textContent).toContain("when your list is short");
    expect(within(sheet()).queryByRole("button", { name: /^When my list/ })).toBeNull();
    const own = within(sheet()).getByLabelText<HTMLInputElement>("A time of your own");
    const put = () => within(sheet()).getByRole<HTMLButtonElement>("button", { name: "Put off" });
    expect(momentOf(own.value, NOW)).not.toBeNull();
    for (const wrong of ["", "2020-01-01T09:00", "2099-01-01T09:00"]) {
      fireEvent.change(own, { target: { value: wrong } });
      expect(put().disabled, wrong).toBe(true);
    }
    fireEvent.change(own, { target: { value: ownTime(NOW).first } });
    fireEvent.click(put());
    await home();
    expect(it.told[1]).toEqual({ path, id: ID, threads, until: momentOf(ownTime(NOW).first, NOW) });
    undo();
    await waitFor(() => expect(it.told).toHaveLength(3));
    expect(it.told[2]).toEqual({ path, id: ID, threads, until: NOW + 14 * 86_400, when_short: true });

    // It would be back in a minute.
    left = SHORT_LIST + 1;
    it.says(inbox);
    cleanup();
    start(homeHref(), paired());
    await home();
    await open();
    later();
    expect(within(sheet()).queryByRole("button", { name: /^When my list/ })).toBeNull();
  });

  it("is not there for a session that has nothing to put off", async () => {
    session(puts);
    await enter();
    expect(screen.queryByRole("button", { name: /^Later/ })).toBeNull();
  });

  it("is on every card and row of the inbox, for the one that asks", async () => {
    const it = session(puts);
    const { parent, active } = busyHome.families[0]!;
    const member = active.find((t) => t.id !== parent.id)!;
    const asker = busyHome.waiting.find((w) => w.kind === "question")!;
    const [, other] = busyHome.snoozed;
    const waiting = [
      { ...asker, thread_id: member.id, title: member.title, repo: member.repo },
      { ...asker, kind: "your_turn", key: "turn", thread_id: TALK.id, title: TALK.title, repo: TALK.repo },
      { ...asker, kind: "update_ready", key: "update", thread_id: null, title: "A new version" },
    ];
    let page = { ...busyHome, threads: [TALK], waiting, snoozed: [other!] };
    const usually = handler;
    handler = (path, init) => (path === "home" ? { body: page } : usually(path, init));
    start(homeHref(), paired());
    await home();
    expect(screen.getAllByRole("button", { name: /^Later/ }).map((b) => b.getAttribute("aria-label")).sort())
      .toEqual([`Later: ${member.title}`, `Later: ${TALK.title}`].sort());
    page = { ...page, waiting: waiting.slice(1), snoozed: [{ ...waiting[0]!, until: hour!.until, when_short: false }, other!] };
    later(member.title);
    pick(hour!.name);
    // The member that asks, and not its family.
    await waitFor(() => expect(it.told).toEqual([{ path, id: ID, threads: [member.id], until: hour!.until }]));
    // At once, without waiting for the next round.
    const line = await screen.findByRole("button", { name: "2 snoozed" });
    expect(screen.queryByRole("button", { name: `Later: ${member.title}` })).toBeNull();
    fireEvent.click(line);
    page = { ...page, snoozed: [other!] };
    fireEvent.click(screen.getByRole("button", { name: `Back to inbox: ${member.title}` }));
    await screen.findByRole("button", { name: "1 snoozed" });
    expect(it.told[1]).toEqual({ path, id: ID, threads: [member.id], until: null });
  });
});
