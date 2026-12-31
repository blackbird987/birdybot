// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DevicesResponse, HomeResponse, PushRequest, ThreadResponse } from "../contract";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { devices as sample } from "../fixtures/devices";
import { busyHome } from "../fixtures/home";
import { mainThread } from "../fixtures/main-thread";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, type Device, LoginContext } from "./lib/login";
import { startWorker } from "./lib/notifications";
import { devicesHref, homeHref, pageAddress, parseRoute, projectsHref, shareHref, threadHref } from "./lib/router";
import type { Shared } from "./lib/worker";

/** Notifications on this device, and what another app shared, in a browser that is made up here. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const ROOT = "https://bot.example.ts.net:8443/";
const TOKEN = "a-token-of-an-invented-phone";
const KEPT = "own-app:test";
const PHONE = "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0 Mobile Safari/537.36";
const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/19.0 Safari/604.1";

const bytes = (first: number) => new Uint8Array(65).fill(7).fill(first, 0, 1).buffer;
const text = (key: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(key))).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
const KEY = bytes(4);
const ENDPOINT = "https://push.example.org/one";

type Answer = { status?: number; body?: unknown };
let bot: DevicesResponse;
let botKey: Answer;
let taking: Answer;
let ending: Answer;
let home: HomeResponse;
let thread: ThreadResponse;
let testing: () => Answer | Promise<Answer>;
let posts: { path: string; body: unknown }[];
let asked: string[];
let agent: string;
let permission: NotificationPermission;
/** What the owner says when the browser asks. */
let says: NotificationPermission;
let address: { endpoint: string; key: ArrayBuffer } | null;
let subscribe: (options: PushSubscriptionOptionsInit) => Promise<void>;
let steps: string[];
let tell: (data: unknown) => void;
let stored: Map<string, Response>;
/** The notifications that are on the screen of the device. */
let onScreen: { tag: string; data: unknown; close: () => void }[];
let hidden: boolean;
let device: Device;

const refuse = (status: number, code: string, message: string): Answer => ({ status, body: { error: { code, message } } });
const setPush = (push: boolean) => {
  bot = { ...bot, devices: bot.devices.map((one) => (one.this ? { ...one, push } : one)) };
};
const subscription = () =>
  address && {
    endpoint: address.endpoint,
    options: { applicationServerKey: address.key },
    toJSON: () => ({ endpoint: ENDPOINT, keys: { p256dh: "a-point", auth: "a-secret" } }),
    unsubscribe: async () => {
      steps.push("unsubscribe");
      address = null;
      return true;
    },
  };
const pushManager = {
  getSubscription: async () => subscription(),
  subscribe: async (options: PushSubscriptionOptionsInit) => {
    steps.push("subscribe");
    await subscribe(options);
    address = { endpoint: ENDPOINT, key: KEY };
    return subscription();
  },
};
const register = vi.fn(async (_url: URL, _options: RegistrationOptions) => ({ pushManager }));

const getNotifications = async () => [...onScreen];
const put = (tag: string, data: unknown) => {
  const one = { tag, data, close: () => void (onScreen = onScreen.filter((other) => other !== one)) };
  onScreen.push(one);
};
const tags = () => onScreen.map(({ tag }) => tag);

async function answer(path: string, init: RequestInit): Promise<Answer> {
  asked.push(path);
  if (init.method === "POST") {
    const body = JSON.parse(String(init.body)) as Partial<PushRequest>;
    posts.push({ path, body });
    if (path === "push") {
      if ((taking.status ?? 200) === 200) {
        setPush(true);
        bot = { ...bot, devices: bot.devices.map((one) => (one.this ? { ...one, pings: body.pings ?? one.pings } : one)) };
      }
      return taking;
    }
    if (path === "push/off") {
      steps.push("off");
      if ((ending.status ?? 200) === 200) setPush(false);
      return ending;
    }
    if (path === "push/test") return testing();
  }
  if (path === "push") return botKey;
  if (path === "devices") return { body: bot };
  if (path === "home") return { body: home };
  if (path.startsWith("threads/")) return { body: thread };
  return refuse(404, "not_found", "There is no such thing.");
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("own-app:device", TOKEN);
  bot = sample;
  botKey = { body: { key: text(KEY) } };
  taking = { body: { push: true } };
  ending = { body: { push: false } };
  home = busyHome;
  testing = () => ({ body: { id: "one", outcome: "taken", status: 201 } });
  posts = [];
  asked = [];
  steps = [];
  agent = PHONE;
  permission = "default";
  says = "granted";
  address = null;
  subscribe = async () => {};
  stored = new Map();
  onScreen = [];
  hidden = false;
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  register.mockClear();
  vi.spyOn(navigator, "userAgent", "get").mockImplementation(() => agent);
  vi.stubGlobal("isSecureContext", true);
  const listeners = new Set<(event: { data: unknown }) => void>();
  tell = (data) => listeners.forEach((one) => one({ data }));
  Object.defineProperty(navigator, "serviceWorker", {
    configurable: true,
    value: {
      register,
      ready: Promise.resolve({ pushManager }),
      getRegistration: async () => ({ pushManager, getNotifications }),
      addEventListener: (_name: string, one: (event: { data: unknown }) => void) => void listeners.add(one),
    },
  });
  vi.stubGlobal("PushManager", class {});
  vi.stubGlobal("Notification", {
    get permission() {
      return permission;
    },
    requestPermission: async () => {
      steps.push("ask");
      return (permission = says);
    },
  });
  vi.stubGlobal("caches", {
    match: async (url: string) => stored.get(url)?.clone(),
    open: async () => ({
      keys: async () => [...stored.keys()].map((url) => ({ url })),
      delete: async ({ url }: { url: string }) => stored.delete(url),
    }),
    delete: async () => stored.clear(),
  });
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const root = new URL("api/v1/", document.baseURI).href;
    if (!url.href.startsWith(root)) return new Response("");
    const { status = 200, body } = await answer(url.href.slice(root.length), init);
    return new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(navigator, "serviceWorker");
});

const isOn = () => {
  permission = "granted";
  address = { endpoint: ENDPOINT, key: KEY };
  setPush(true);
};
async function start(hash = devicesHref(), title = "Devices and apps") {
  history.replaceState(null, "", hash);
  device = createDevice();
  const { data, login } = createClient(device);
  startWorker(device);
  const view = render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await screen.findByRole("heading", { level: 1, name: title });
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  return view;
}
const part = () => within(screen.getByRole("region", { name: "Notifications" }));
const ON = "Turn on notifications";
const TEST = "Send a test";
const button = (name: string) => part().findByRole<HTMLButtonElement>("button", { name });
const press = async (name: string) => {
  const one = await button(name);
  await waitFor(() => expect(one.disabled).toBe(false));
  fireEvent.click(one);
};
const noButton = () => expect(part().queryByRole("button")).toBeNull();
const front = () => act(async () => void window.dispatchEvent(new Event("focus")));
const arrive = (id: string, shown = true, at = Date.now() / 1000) =>
  act(async () => {
    stored.set(`${ROOT}worker/arrived/${id}`, new Response(JSON.stringify({ id, at, shown })));
    tell({ kind: "arrived", id });
  });

describe("the worker", () => {
  it("starts with the app, also while notifications are off", async () => {
    await start();
    expect(register).toHaveBeenCalledOnce();
    expect(register.mock.calls[0]![0].href).toBe("https://bot.example.ts.net:8443/worker.js");
    expect(register.mock.calls[0]![1]).toEqual({ updateViaCache: "none" });
  });

  it("does not start in an installed app of our own or on a plain address", async () => {
    agent = `${PHONE} OwnApp/0.1.0 (android)`;
    startWorker(createDevice());
    agent = PHONE;
    vi.stubGlobal("isSecureContext", false);
    startWorker(createDevice());
    expect(register).not.toHaveBeenCalled();
  });

  it("only opens a page of this app after a tap", async () => {
    await start();
    for (const to of ["https://example.org/", "javascript:alert(1)", 5, undefined]) tell({ kind: "open", to });
    tell(null);
    expect(window.location.hash).toBe("#/devices");
    await act(async () => tell({ kind: "open", to: "#/share" }));
    expect(window.location.hash).toBe("#/share");
  });
});

describe("Tailscale on this phone", () => {
  it("says on Android how it stays on, and nowhere else", async () => {
    const view = await start();
    expect(part().getByText(/Always-on VPN/).textContent).toContain("Leave \"Block connections without VPN\" off");
    view.unmount();
    agent = "Mozilla/5.0 (X11; Linux x86_64) Chrome/140.0.0.0 Safari/537.36";
    await start();
    expect(part().queryByText(/Always-on VPN/)).toBeNull();
  });
});

describe("turning them on", () => {
  it("asks, makes an address and gives it to the bot", async () => {
    address = { endpoint: "https://push.example.org/older", key: bytes(5) };
    let options: PushSubscriptionOptionsInit | undefined;
    subscribe = async (given) => void (options = given);
    await start();
    await press(ON);
    await button(TEST);
    // The older address goes first, a browser takes no second one with another key.
    expect(steps).toEqual(["ask", "unsubscribe", "subscribe"]);
    expect(options).toEqual({ userVisibleOnly: true, applicationServerKey: text(KEY) });
    expect(posts).toEqual([{ path: "push", body: { endpoint: ENDPOINT, p256dh: "a-point", auth: "a-secret" } }]);
    expect(part().queryByRole("button", { name: ON })).toBeNull();
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Notifications on this device");
  });

  it("says that it is busy for as long as the browser takes", async () => {
    let done = () => {};
    subscribe = () => new Promise((resolve) => (done = resolve));
    await start();
    await press(ON);
    expect((await button("Turning on")).disabled).toBe(true);
    expect(part().getByRole("status").textContent).toContain("half a minute");
    await act(async () => done());
    await button(TEST);
  });

  it("takes the address back when the bot does not want it, and says why", async () => {
    taking = refuse(400, "bad_request", "This browser uses a push service the bot does not know (push.example.org). That is not your phone refusing it.");
    await start();
    await press(ON);
    expect((await part().findByRole("alert")).textContent).toContain("That is not your phone refusing it.");
    expect(address).toBeNull();
    await button(ON);
  });

  it("says what the browser said when it can't make one", async () => {
    subscribe = async () => Promise.reject(new DOMException("Registration failed - push service error", "AbortError"));
    await start();
    await press(ON);
    expect((await part().findByRole("alert")).textContent).toBe(
      "This browser could not turn them on. It said: Registration failed - push service error",
    );
    expect(posts).toEqual([]);
  });

  it("stays off when you close the question, and leads to the settings when you say no", async () => {
    says = "default";
    await start();
    await press(ON);
    expect((await part().findByRole("alert")).textContent).toContain("still off");
    says = "denied";
    await press(ON);
    await part().findByText(/not allowed for this page/);
    noButton();
    expect(part().queryByRole("alert")).toBeNull();
    expect(steps).toEqual(["ask", "ask"]);
  });

  it("waits for the key of the bot, and gets it once the bot is back", async () => {
    botKey = refuse(503, "unavailable", "This bot sends no notifications.");
    await start();
    expect((await part().findByRole("alert")).textContent).toBe("This bot sends no notifications.");
    expect((await button(ON)).disabled).toBe(true);
    botKey = { body: { key: text(KEY) } };
    await front();
    await waitFor(async () => expect((await button(ON)).disabled).toBe(false));
    expect(part().queryByRole("alert")).toBeNull();
  });
});

describe("what is true on the phone", () => {
  it("is read again each time you come back", async () => {
    isOn();
    await start();
    await button(TEST);
    permission = "denied";
    await front();
    await part().findByText(/not allowed/);
    noButton();
    // Asking again is what the phone goes back to.
    permission = "default";
    await front();
    await button(ON);
    permission = "granted";
    await front();
    await button(TEST);
    address = null;
    await front();
    await button(ON);
  });

  it("is off with an address for another key, or one the bot does not have", async () => {
    isOn();
    address = { endpoint: ENDPOINT, key: bytes(5) };
    const { unmount } = await start();
    await button(ON);
    unmount();
    isOn();
    setPush(false);
    await start();
    await button(ON);
  });

  it("has no dead button where it can't work", async () => {
    vi.stubGlobal("isSecureContext", false);
    const { unmount } = await start();
    expect(part().getByText(/only work at an address with https/)).toBeTruthy();
    noButton();
    unmount();
    vi.stubGlobal("isSecureContext", true);
    Reflect.deleteProperty(window, "PushManager");
    const second = await start();
    expect(part().getByText("This browser can't show them.")).toBeTruthy();
    noButton();
    second.unmount();
    agent = IPHONE;
    await start();
    expect(part().getByText(/only work in the installed app/)).toBeTruthy();
    noButton();
    expect(asked).not.toContain("push");
  });

  it("is not there in an installed app of our own, or with sample data", async () => {
    agent = `${PHONE} OwnApp/0.1.0 (android)`;
    const { unmount } = await start();
    expect(screen.queryByRole("region", { name: "Notifications" })).toBeNull();
    unmount();
    agent = PHONE;
    render(
      <DataContext value={fixtureData}>
        <App />
      </DataContext>,
    );
    await screen.findByRole("region", { name: "Connected" });
    expect(screen.queryByRole("region", { name: "Notifications" })).toBeNull();
  });
});

describe("what they are about", () => {
  beforeEach(isOn);
  const EVERYTHING = "Everything in the Inbox";
  const ASKS = "Only what asks something";
  const chosen = () => part().getAllByRole("button", { pressed: true }).map((one) => one.textContent);

  it("is everything until you choose, and is kept by the bot", async () => {
    await start();
    await button(TEST);
    expect(chosen()).toEqual([EVERYTHING]);
    await press(ASKS);
    await waitFor(() => expect(bot.devices.find((one) => one.this)!.pings).toBe("asks"));
    expect(chosen()).toEqual([ASKS]);
    expect(part().getByText(/Not when a session has only finished/)).toBeTruthy();
    // The address it has already, so nothing starts over.
    expect(posts).toEqual([{ path: "push", body: { endpoint: ENDPOINT, p256dh: "a-point", auth: "a-secret", pings: "asks" } }]);
    expect(steps).toEqual([]);
    await press(ASKS);
    expect(posts).toHaveLength(1);
  });

  it("goes back when the bot did not take it, and says so", async () => {
    taking = refuse(503, "unavailable", "Not now.");
    await start();
    await press(ASKS);
    expect((await part().findByRole("alert")).textContent).toBe("Not now.");
    expect(chosen()).toEqual([EVERYTHING]);
  });

  it("leaves the last test where it is", async () => {
    await start();
    await press(TEST);
    await part().findByText(/^The push service took it/);
    await press(ASKS);
    await waitFor(() => expect(chosen()).toEqual([ASKS]));
    expect(part().getByText(/^The push service took it/)).toBeTruthy();
  });

  it("can be nothing: first at the bot, then in the browser", async () => {
    await start();
    await press("Off");
    await button(ON);
    expect(steps).toEqual(["off", "unsubscribe"]);
    expect(posts).toEqual([{ path: "push/off", body: {} }]);
    expect(address).toBeNull();
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Notifications on this device");
    // Turning them on again keeps what was chosen, so it says nothing about that.
    await press(ON);
    await button(TEST);
    expect(posts[1]!.body).not.toHaveProperty("pings");
  });

  it("stays on when the bot could not be told", async () => {
    ending = refuse(503, "unavailable", "Not now.");
    await start();
    await press("Off");
    expect((await part().findByRole("alert")).textContent).toBe("Not now.");
    await button(TEST);
    expect(address).not.toBeNull();
  });
});

describe("one that was dealt with", () => {
  const OPEN = "900000000000000001";
  const DONE = "900000000000000002";
  const BEFORE = { to: "#/", at: NOW - 60 };
  beforeEach(() => {
    home = { ...busyHome, generated_at: NOW, inbox_places: [OPEN] };
  });
  const settled = () => act(async () => void (await new Promise((done) => setTimeout(done, 50))));

  it("goes when Home comes in, and what is open or newer stays", async () => {
    put(OPEN, BEFORE);
    put(DONE, BEFORE);
    put("900000000000000003", { to: "#/", at: NOW + 5 });
    put("inbox", { ...BEFORE, places: [DONE, OPEN] });
    put("", { to: "#/devices" });
    await start(projectsHref(), "Home");
    await waitFor(() => expect(tags()).not.toContain(DONE));
    expect(tags()).toEqual([OPEN, "900000000000000003", "inbox", ""]);
  });

  it("goes for how many there are when none of them is left, or the Inbox is looked at", async () => {
    put("inbox", { ...BEFORE, places: [DONE] });
    const first = await start(projectsHref(), "Home");
    await waitFor(() => expect(tags()).toEqual([]));
    first.unmount();
    put("inbox", { ...BEFORE, places: null });
    hidden = true;
    const second = await start(homeHref(), "Home");
    await settled();
    expect(tags()).toEqual(["inbox"]);
    second.unmount();
    hidden = false;
    await start(homeHref(), "Home");
    await waitFor(() => expect(tags()).toEqual([]));
  });

  it("stays when the bot has no list", async () => {
    const { inbox_places: _, ...older } = home;
    home = older as HomeResponse;
    put(DONE, BEFORE);
    await start(projectsHref(), "Home");
    await settled();
    expect(tags()).toEqual([DONE]);
  });

  it("goes for the session that is open here, and never with sample data", async () => {
    thread = mainThread;
    const { id, title } = thread.thread;
    home = { ...home, inbox_places: [id, OPEN] };
    put(id, BEFORE);
    put(OPEN, BEFORE);
    history.replaceState(null, "", threadHref(id));
    const sampled = render(
      <DataContext value={fixtureData}>
        <App />
      </DataContext>,
    );
    await settled();
    expect(tags()).toEqual([id, OPEN]);
    sampled.unmount();
    await start(threadHref(id), title);
    await waitFor(() => expect(tags()).toEqual([OPEN]));
  });
});

describe("a test", () => {
  beforeEach(isOn);

  it("says when it was taken, and then when it arrived", async () => {
    await start();
    await press(TEST);
    expect((await part().findByText(/^The push service took it at \d\d:\d\d\./)).textContent).toContain("did not arrive here yet");
    expect(posts).toEqual([{ path: "push/test", body: { endpoint: ENDPOINT } }]);
    await arrive("another");
    expect(part().queryByText(/^Arrived/)).toBeNull();
    await arrive("one");
    expect(part().getByText(/^Arrived at \d\d:\d\d\. If you saw nothing, your phone hid it\.$/)).toBeTruthy();
  });

  it("is still there after a reload, without the address", async () => {
    const first = await start();
    await press(TEST);
    await part().findByText(/^The push service took it/);
    first.unmount();
    expect(localStorage.getItem(KEPT)).not.toContain(ENDPOINT);
    await arrive("one", false);
    await start();
    await part().findByText(/^Arrived at \d\d:\d\d, but this browser could not show it\.$/);
  });

  it("says after a while that the phone may hold it back", async () => {
    await start();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
    fireEvent.click(part().getByRole("button", { name: TEST }));
    await act(async () => void (await vi.advanceTimersByTimeAsync(1000)));
    expect(part().getByText(/did not arrive here yet/)).toBeTruthy();
    await act(async () => void (await vi.advanceTimersByTimeAsync(31_000)));
    expect(part().getByText(/your phone may be holding it back/)).toBeTruthy();
  });

  it("says why it was not sent", async () => {
    await start();
    for (const [outcome, status, line] of [
      ["refused", 403, "Not sent. The push service refused it (403)."],
      ["refused", 410, /does not know this device yet \(410\).*try again in a moment/],
      ["unreachable", null, "Not sent. The bot could not reach the push service."],
    ] as const) {
      testing = () => ({ body: { id: "one", outcome, status } });
      await press(TEST);
      await part().findByText(line);
    }
    testing = () => refuse(429, "rate_limited", "That is a lot of tests. Wait a moment.");
    await press(TEST);
    expect((await part().findByRole("alert")).textContent).toBe("That is a lot of tests. Wait a moment.");
    expect(part().queryByText(/^Not sent/)).toBeNull();
  });

  it("leads back to turning them on when that address is over", async () => {
    await start();
    testing = () => {
      setPush(false);
      return { body: { id: "one", outcome: "gone", status: 410 } };
    };
    await press(TEST);
    await button(ON);
    expect(part().getByText(/no longer knows this device \(410\)/)).toBeTruthy();
    expect(address).toBeNull();
    await press(ON);
    await button(TEST);
    expect(part().queryByText(/no longer knows/)).toBeNull();
    testing = () => {
      setPush(false);
      return refuse(409, "stale", "The bot has no notifications for this device any more. Turn them on again.");
    };
    await press(TEST);
    await button(ON);
    expect(part().getByRole("alert").textContent).toContain("Turn them on again.");
    expect(address).toBeNull();
  });
});

it("leaves nothing on the device after a logout", async () => {
  isOn();
  localStorage.setItem(KEPT, "{}");
  await start();
  await button(TEST);
  await arrive("one");
  put("900000000000000001", { to: "#/", at: NOW });
  await act(async () => device.drop(TOKEN));
  await waitFor(() => expect(address).toBeNull());
  await waitFor(() => expect(onScreen).toEqual([]));
  expect(stored.size).toBe(0);
  expect(localStorage.getItem(KEPT)).toBeNull();
});

describe("what another app shared", () => {
  const share = (shared: Partial<Shared>) => {
    const all: Shared = { id: "s1", at: NOW, title: "", text: "", url: "", cut: false, pictures: 0, left_out: 0, ...shared };
    stored.set(`${ROOT}worker/shared`, new Response(JSON.stringify(all)));
    for (let at = 0; at < all.pictures; at++) stored.set(`${ROOT}worker/shared/${all.id}/${at}`, new Response("x"));
  };
  const terms = () => screen.getAllByRole("term").map((one) => `${one.textContent}: ${one.nextElementSibling!.textContent}`);
  const open = (hash = shareHref()) => start(hash, "Shared");

  it("has an address of its own", () => {
    expect(parseRoute("#/share")).toEqual({ page: "share", again: false });
    expect(parseRoute("#/share/again")).toEqual({ page: "share", again: true });
    expect(parseRoute("#/share/else")).toEqual({ page: "unknown" });
    expect(parseRoute("#/share/again/more")).toEqual({ page: "unknown" });
    for (const again of [true, false]) expect(pageAddress({ page: "share", again })).toBe(shareHref(again));
  });

  it("is shown back as plain text, and says that it went nowhere", async () => {
    share({ title: "A title", text: "Look <b>here</b>: https://example.org/a", pictures: 2 });
    await open();
    expect(terms()).toEqual(["Title: A title", "Text: Look <b>here</b>: https://example.org/a", "Link: https://example.org/a", "Pictures: "]);
    expect(screen.getAllByRole("img")).toHaveLength(2);
    expect(document.querySelector('a[href*="example.org"]')).toBeNull();
    expect(screen.getByText(/only a test. Nothing was sent/)).toBeTruthy();
    expect(posts).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    await screen.findByText(/^Nothing is here/);
    expect(stored.size).toBe(0);
  });

  it("takes the link from its own place first, and says what is missing", async () => {
    share({ url: "https://example.org/b", cut: true, left_out: 2 });
    await open();
    expect(terms()).toEqual(["Link: https://example.org/b"]);
    expect(screen.getByText(/The text was too long/)).toBeTruthy();
    expect(screen.getByText(/^2 files are not here/)).toBeTruthy();
  });

  it("shows the next one when the page comes back to the front", async () => {
    await open();
    await screen.findByText(/^Nothing is here/);
    share({ id: "s2", text: "The next one" });
    await front();
    await screen.findByText("The next one");
  });

  it("asks to share it once more when the app was not ready", async () => {
    share({ text: "An older one" });
    await open(shareHref(true));
    expect(screen.getByText(/Share it once more/)).toBeTruthy();
    expect(screen.queryByText("An older one")).toBeNull();
  });
});
