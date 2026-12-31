// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DevicesResponse, KnownDevice } from "../contract";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { devices as sample } from "../fixtures/devices";
import { botSettings } from "../fixtures/bot-settings";
import { busyHome } from "../fixtures/home";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { listenForInstall } from "./lib/install";
import { createDevice, LoginContext } from "./lib/login";
import { devicesHref, homeHref, parseRoute } from "./lib/router";
import { isNewer, openInApp, shellOf } from "./lib/shell";
import { media } from "./test-media";

/** Who is let in, on a page with https, like the installed apps have it. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const KEY = "own-app:device";
const TOKEN = "a-token-of-an-invented-phone";
const CODE = "QX7M4RTB";
const LINK = `https://bot.example.ts.net:8443/#/pair/${CODE}`;
const PHONE = "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0 Mobile Safari/537.36";
const COMPUTER = "Mozilla/5.0 (X11; Linux x86_64; rv:150.0) Gecko/20100101 Firefox/150.0";

type Answer = { status?: number; body?: unknown };
let bot: DevicesResponse;
/** In place of the usual answer to a POST. */
let instead: ((path: string) => Answer | Promise<Answer>) | null;
/** The names of the schedules of a forgotten one. */
let goOn: string[];
let posts: { path: string; body: unknown }[];
let index: string;
let looked: number;
let clock: number;
let agent: string;

const refuse = (status: number, code: string, message: string): Answer => ({ status, body: { error: { code, message } } });
const gone = (ids: readonly string[]) => {
  bot = { ...bot, devices: bot.devices.filter(({ id }) => !ids.includes(id)) };
};
const newcomer = (name: string): KnownDevice => ({
  id: "e".repeat(16), name, created_at: NOW, last_seen_at: NOW, this: false, added_by: "Android Chrome", added: [], push: false, pings: "all",
});

async function answer(path: string, init: RequestInit & { headers: Record<string, string> }): Promise<Answer> {
  if (init.headers.Authorization !== `Bearer ${TOKEN}`) return refuse(401, "unauthorized", "This device is not paired.");
  if (init.method === "POST") {
    const body = JSON.parse(String(init.body)) as { with_added?: boolean };
    posts.push({ path, body });
    if (instead) return instead(path);
    if (path === "devices") return { body: { code: CODE, link: LINK, until: clock + 300, note: null } };
    const device = bot.devices.find(({ id }) => path === `devices/${id}/forget`);
    if (!device) return refuse(404, "not_found", "That device is already gone.");
    const ids = [device.id, ...(body.with_added ? device.added : [])];
    gone(ids);
    return { body: { gone: ids.length, schedules: goOn } };
  }
  if (path === "devices") return { body: bot };
  if (path === "home") return { body: busyHome };
  if (path === "settings") return { body: botSettings };
  return refuse(404, "not_found", "There is no such thing.");
}

beforeEach(() => {
  history.replaceState(null, "", "#/");
  localStorage.clear();
  localStorage.setItem(KEY, TOKEN);
  bot = sample;
  instead = null;
  goOn = [];
  posts = [];
  looked = 0;
  clock = NOW;
  agent = COMPUTER;
  vi.spyOn(navigator, "userAgent", "get").mockImplementation(() => agent);
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit & { headers: Record<string, string> }) => {
    if (url.href === new URL("index.html", document.baseURI).href) {
      looked++;
      return new Response(index);
    }
    const root = new URL("api/v1/", document.baseURI).href;
    expect(url.href.startsWith(root)).toBe(true);
    const { status = 200, body } = await answer(url.href.slice(root.length), init);
    return new Response(JSON.stringify(body), { status, headers: { Date: new Date(clock * 1000).toUTCString() } });
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function start(hash = devicesHref()) {
  history.replaceState(null, "", hash);
  const { data, login } = createClient(createDevice());
  const { container } = render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await screen.findByRole("heading", { level: 1, name: hash === devicesHref() ? "Devices and apps" : "Home" });
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  return container;
}
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const list = () => within(screen.getByRole("region", { name: "Connected" })).getAllByRole("listitem");
const sheet = () => within(screen.getByRole("dialog"));
/** What the page asks for again by itself, right now. */
const askAgain = () => act(async () => void window.dispatchEvent(new Event("online")));

describe("who is let in", () => {
  it("is on the page Settings, one tap from home, and says who is who", async () => {
    await start(homeHref());
    fireEvent.click(await screen.findByRole("link", { name: "Settings" }));
    fireEvent.click(await screen.findByRole("link", { name: /^Devices and apps/ }));
    await screen.findByRole("heading", { level: 1, name: "Devices and apps" });
    const rows = await waitFor(list);
    // This one first, and then who was here last.
    expect(rows.map((row) => row.querySelector("p")!.textContent)).toEqual(["Android Chrome", "Linux app", "Android app", "Linux Firefox"]);
    expect(rows[0]!.textContent).toContain("This device");
    expect(rows[1]!.textContent).toContain("Seen 4 min ago");
    expect(rows[1]!.textContent).toContain("Added 90 min ago from Android app");
    expect(rows[3]!.textContent).toContain("Added 40 days ago with a code from the bot");
  });

  it("only shows them where nothing can be changed", async () => {
    history.replaceState(null, "", devicesHref());
    render(
      <DataContext value={fixtureData}>
        <App />
      </DataContext>,
    );
    await waitFor(() => expect(list()).toHaveLength(4));
    expect(screen.queryByRole("button", { name: /Forget|code/ })).toBeNull();
  });
});

describe("forgetting a device", () => {
  it("asks first, and Enter does not go through by itself", async () => {
    await start();
    press("Forget Linux Firefox");
    expect(sheet().getByRole("heading", { name: "Forget Linux Firefox?" })).toBeTruthy();
    expect(document.activeElement?.textContent).toBe("Cancel");
    // It added nobody, so there is one way to do it.
    expect(sheet().queryByRole("button", { name: /it added|Only this one/ })).toBeNull();
    fireEvent.click(sheet().getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts).toEqual([]);
    press("Forget Linux Firefox");
    fireEvent.click(sheet().getByRole("button", { name: "Forget it" }));
    await waitFor(() => expect(list()).toHaveLength(3));
    expect(posts).toEqual([{ path: `devices/${"a".repeat(16)}/forget`, body: { with_added: false } }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("Linux Firefox is forgotten")).toBeTruthy();
  });

  it("names what it added, and takes those along only when you say so", async () => {
    await start();
    press("Forget Android app");
    expect(sheet().getByText(/It added Linux app\./)).toBeTruthy();
    fireEvent.click(sheet().getByRole("button", { name: "Only this one" }));
    await waitFor(() => expect(list()).toHaveLength(3));
    expect(posts.at(-1)!.body).toEqual({ with_added: false });
    bot = sample;
    await askAgain();
    await waitFor(() => expect(list()).toHaveLength(4));
    press("Forget Android app");
    fireEvent.click(sheet().getByRole("button", { name: "Forget it and the one it added" }));
    await waitFor(() => expect(list()).toHaveLength(2));
    expect(posts.at(-1)!.body).toEqual({ with_added: true });
    expect(screen.getByText("2 devices are forgotten")).toBeTruthy();
  });

  it("names the schedules that go on without it", async () => {
    goOn = ["Count the apples", "Update the tide tables"];
    await start();
    press("Forget Linux Firefox");
    fireEvent.click(sheet().getByRole("button", { name: "Forget it" }));
    expect((await sheet().findByRole("status")).textContent)
      .toBe('It is forgotten. 2 schedules made from there go on: "Count the apples" and "Update the tide tables".');
    expect(sheet().getByRole("link", { name: "See your schedules" }).getAttribute("href")).toBe("#/settings");
    fireEvent.click(sheet().getByRole("button", { name: "Leave them on" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(list()).toHaveLength(3);
  });

  it("logs out here when it is this one", async () => {
    const container = await start();
    press("Forget Android Chrome");
    expect(sheet().getByText("You are logged out here right away.")).toBeTruthy();
    expect(sheet().getByRole("button", { name: "Forget it and the 2 it added" })).toBeTruthy();
    fireEvent.click(sheet().getByRole("button", { name: "Only this one" }));
    await screen.findByRole("heading", { name: "Connect this device" });
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(container.textContent).not.toContain("Linux Firefox");
  });

  it("says why it did not work, and stays open", async () => {
    await start();
    instead = () => refuse(409, "stale", "Nobody could open the app after that. See `/app devices` first.");
    press("Forget Android Chrome");
    fireEvent.click(sheet().getByRole("button", { name: "Only this one" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("Nobody could open the app after that. See /app devices first.");
    expect(alert.querySelector("code")!.textContent).toBe("/app devices");
    expect(localStorage.getItem(KEY)).toBe(TOKEN);
    instead = () => Promise.reject(new TypeError("Failed to fetch"));
    fireEvent.click(sheet().getByRole("button", { name: "Only this one" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("could not be reached"));
  });
});

describe("adding a device", () => {
  it("makes a code after a tap, that can be read, copied and counted down", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW * 1000 });
    const copied: string[] = [];
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator) as Navigator, {}));
    Object.defineProperty(navigator, "clipboard", { value: { writeText: async (text: string) => void copied.push(text) } });
    const container = await start();
    expect(container.textContent).not.toContain(CODE);
    expect(posts).toEqual([]);
    press("Make a code");
    const box = await screen.findByRole("group", { name: "Code for another device" });
    expect(posts).toEqual([{ path: "devices", body: {} }]);
    expect(box.textContent).toContain(CODE);
    expect(document.activeElement).toBe(box);
    // One that counts out loud is no help.
    const timer = within(box).getByRole("timer");
    expect(timer.textContent).toMatch(/another (5:00|4:5\d)$/);
    expect(timer.closest("[aria-live], [role=status]")).toBeNull();
    fireEvent.click(within(box).getByRole("button", { name: "Copy code" }));
    fireEvent.click(within(box).getByRole("button", { name: "Copy link" }));
    await waitFor(() => expect(copied).toEqual([CODE, LINK]));
    clock += 200;
    await act(() => vi.advanceTimersByTimeAsync(200_000));
    expect(within(box).getByRole("timer").textContent).toMatch(/another 1:\d\d$/);
    clock += 100;
    await act(() => vi.advanceTimersByTimeAsync(100_000));
    expect(container.textContent).not.toContain(CODE);
    expect(within(box).getByText("This code no longer works.")).toBeTruthy();
    fireEvent.click(within(box).getByRole("button", { name: "Make a code" }));
    await waitFor(() => expect(container.textContent).toContain(CODE));
    expect(posts).toHaveLength(2);
  });

  it("says who came in with it, and what is wrong with the address", async () => {
    const container = await start();
    instead = () => ({ body: { code: CODE, link: LINK, until: NOW + 300, note: "This link has no https. Run `scripts/app_https.py on` once." } });
    press("Make a code");
    await screen.findByText("scripts/app_https.py on");
    expect(container.textContent).not.toContain("`");
    bot = { ...bot, devices: [...bot.devices, newcomer("Tablet")] };
    await askAgain();
    expect(await screen.findByText("Tablet is connected.")).toBeTruthy();
    expect(container.textContent).not.toContain(CODE);
    expect(list()).toHaveLength(5);
    // The code is used up, also when the device that came in with it is gone again.
    gone([newcomer("Tablet").id]);
    await askAgain();
    await waitFor(() => expect(list()).toHaveLength(4));
    expect(container.textContent).not.toContain(CODE);
    expect(screen.getByRole("button", { name: "Make a code" })).toBeTruthy();
  });

  it("says why there is none", async () => {
    await start();
    instead = () => refuse(429, "rate_limited", "Too many codes. Try again in a few minutes.");
    press("Make a code");
    expect((await screen.findByRole("alert")).textContent).toBe("Too many codes. Try again in a few minutes.");
    instead = null;
    press("Make a code");
    await screen.findByRole("timer");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

const apps = () => within(screen.getByRole("region", { name: "Apps" }));

describe("the apps", () => {
  it("are downloaded and connected on an Android phone, with a link that is tapped", async () => {
    agent = PHONE;
    const container = await start();
    expect(apps().getByRole("link", { name: "Download the app" }).getAttribute("href")).toBe("shells/own-app.apk");
    expect(apps().getByText(/Version 1\.0\.0, 145 KB/)).toBeTruthy();
    expect(container.innerHTML).not.toContain("intent:");
    press("Connect the app");
    const link = await apps().findByRole("link", { name: "Open the app" });
    expect(link.getAttribute("href")).toBe(
      `intent://pair?address=https%3A%2F%2Fbot.example.ts.net%3A8443&code=${CODE}#Intent;scheme=ownapp;package=app.own.shell;` +
        "S.browser_fallback_url=https%3A%2F%2Fbot.example.ts.net%3A8443%2F%23%2Fdevices;end",
    );
    bot = { ...bot, devices: [...bot.devices, newcomer("Android app")] };
    await askAgain();
    expect(await apps().findByText("Android app is connected.")).toBeTruthy();
    expect(container.innerHTML).not.toContain("intent:");
  });

  it("say how to make one when there is none, on a computer", async () => {
    bot = { ...bot, android: null };
    await start();
    expect(apps().getByText("python scripts/shell_build.py android")).toBeTruthy();
    // The other way needs nothing from the bot.
    expect(apps().getByText(/in Chrome on your phone/)).toBeTruthy();
    expect(apps().queryByRole("link")).toBeNull();
    expect(apps().queryByRole("button", { name: "Connect the app" })).toBeNull();
  });

  it("are for other devices on a computer", async () => {
    await start();
    expect(apps().getByText(/in Chrome on your phone/)).toBeTruthy();
    expect(apps().getByText("python scripts/shell_build.py desktop --install")).toBeTruthy();
    expect(apps().queryByText("python scripts/shell_build.py android")).toBeNull();
    expect(apps().queryByRole("link")).toBeNull();
    expect(apps().queryByRole("button", { name: "Install the app" })).toBeNull();
  });

  it.each([
    ["an older Android app is offered the newer one", `${PHONE} OwnApp/0.9.2`, true],
    ["the same Android app is left alone", `${PHONE} OwnApp/1.0.0`, false],
    ["the desktop app has nothing to download", "Mozilla/5.0 (X11; Linux x86_64) Chrome/150.0 Safari/537.36 OwnApp/0.9.2", false],
  ])("inside one: %s", async (_, inside, offered) => {
    agent = inside;
    await start();
    expect(apps().getByText(new RegExp(`^Version ${shellOf(inside)!.version.replaceAll(".", "\\.")}\\.`))).toBeTruthy();
    expect(apps().queryByRole("link", { name: "Update the app" }) !== null).toBe(offered);
    expect(apps().queryByRole("link", { name: "Download the app" })).toBeNull();
    expect(apps().queryByRole("button", { name: "Connect the app" })).toBeNull();
  });

  it("are told apart by what they add to the name of the browser", () => {
    expect(shellOf(PHONE)).toBeNull();
    expect(shellOf(`${PHONE} OwnApp/1.2.3`)).toEqual({ on: "android", version: "1.2.3" });
    expect(shellOf("X11; Linux OwnApp/2 Electron/45")).toEqual({ on: "linux", version: "2" });
    expect(shellOf(`${PHONE} OwnApp/soon`)).toBeNull();
    expect([["1.10.0", "1.9.9"], ["1.0.1", "1.0"], ["2", "1.9"]].map(([a, b]) => isNewer(a!, b!))).toEqual([true, true, true]);
    expect([["1.0.0", "1.0"], ["1.9.9", "1.10.0"], ["1.0.0", "1.0.0"]].map(([a, b]) => isNewer(a!, b!))).toEqual([false, false, false]);
  });

  it("get nothing in their link that ends it early", () => {
    const link = openInApp("https://a.ts.net", "A;end&x=1", "https://a.ts.net/#/devices;x");
    expect(link.match(/#/g)).toHaveLength(1);
    expect(link.match(/;/g)).toHaveLength(4);
  });
});

describe("installing it from Chrome", () => {
  type Outcome = "accepted" | "dismissed";
  let stop: () => void;
  beforeEach(() => {
    agent = PHONE;
    // Like main.tsx does, before anything is on the page.
    stop = listenForInstall();
  });
  afterEach(() => act(() => stop()));

  /** Chrome says that it can install this page, and `answer` is what the owner then does. */
  async function offer() {
    let answer!: (outcome: Outcome) => void;
    let fail!: () => void;
    const answered = new Promise<{ outcome: Outcome }>((resolve, reject) => {
      answer = (outcome) => resolve({ outcome });
      fail = () => reject(new DOMException("No", "NotAllowedError"));
    });
    const prompt = vi.fn(() => answered);
    const event = Object.assign(new Event("beforeinstallprompt", { cancelable: true }), { prompt });
    await act(async () => void window.dispatchEvent(event));
    return { event, prompt, answer: (outcome: Outcome) => act(async () => answer(outcome)), fail: () => act(async () => fail()) };
  }
  const installed = () => act(async () => void window.dispatchEvent(new Event("appinstalled")));
  const button = () => apps().queryByRole("button", { name: "Install the app" });
  const steps = () => apps().queryByText(/Install and create shortcut/);
  /** The page as an installed app has it. */
  const standalone = () => media((query) => query === "(display-mode: standalone)");

  it("is one tap once Chrome offers it, also when that was before the page was there", async () => {
    const { event, prompt, answer } = await offer();
    // No bar from Chrome over it.
    expect(event.defaultPrevented).toBe(true);
    await start();
    expect(steps()).toBeNull();
    expect(prompt).not.toHaveBeenCalled();
    fireEvent.click(button()!);
    expect(prompt).toHaveBeenCalledTimes(1);
    expect(button()!.hasAttribute("disabled")).toBe(true);
    fireEvent.click(button()!);
    expect(prompt).toHaveBeenCalledTimes(1);
    await answer("accepted");
    expect(button()).toBeNull();
    expect(steps()).toBeNull();
    expect(apps().getByRole("status").textContent).toContain("is installing it");
    expect(document.activeElement).toBe(apps().getByRole("group", { name: "Install the app" }));
    await installed();
    expect(apps().getByRole("status").textContent).toBe(
      "It is installed. Look for Own app among your apps or on your home screen.",
    );
  });

  it("goes before the download, which stays there", async () => {
    await offer();
    await start();
    expect(apps().getAllByRole("heading", { level: 3 }).map((one) => one.textContent)).toEqual([
      "Install the app", "Or download it", "Connect the downloaded app",
    ]);
    expect(apps().getByText(/rules from work or school can refuse/)).toBeTruthy();
    // One of them stands out.
    const primary = button()!.className;
    expect(apps().getByRole("link", { name: "Download the app" }).className).not.toBe(primary);
    expect(apps().getByRole("button", { name: "Connect the app" }).className).not.toBe(primary);
    expect(primary).toContain("bg-foreground");
  });

  it("is told in steps without an offer, and there is a button as soon as one comes", async () => {
    await start();
    expect(button()).toBeNull();
    expect(apps().getAllByRole("listitem").filter((row) => row.closest("ol")).map((row) => row.textContent)).toEqual([
      "Open this page in Chrome itself, if it was opened from another app.",
      "Tap the menu with the three dots.",
      'Tap "Install and create shortcut". An older Chrome calls it "Add to Home screen".',
      'Tap "Install".',
    ]);
    // Chrome makes no offer either when it is there, and does not say which of the two it is.
    expect(apps().getByText(/^Is it on this phone already\?/)).toBeTruthy();
    await offer();
    expect(button()).not.toBeNull();
    expect(steps()).toBeNull();
  });

  it.each(["dismissed", "refused by Chrome"])("falls back to the steps when it was %s", async (how) => {
    const { prompt, answer, fail } = await offer();
    await start();
    fireEvent.click(button()!);
    await (how === "dismissed" ? answer("dismissed") : fail());
    expect(prompt).toHaveBeenCalledTimes(1);
    expect(button()).toBeNull();
    expect(steps()).not.toBeNull();
    // A used offer is not used again, a new one is.
    const next = await offer();
    fireEvent.click(button()!);
    expect(next.prompt).toHaveBeenCalledTimes(1);
    expect(prompt).toHaveBeenCalledTimes(1);
  });

  it("keeps an offer that comes while Chrome still asks", async () => {
    const first = await offer();
    await start();
    fireEvent.click(button()!);
    const second = await offer();
    expect(button()!.hasAttribute("disabled")).toBe(true);
    await first.answer("dismissed");
    fireEvent.click(button()!);
    expect(second.prompt).toHaveBeenCalledTimes(1);
  });

  it("says that it is there, however it was installed and whatever came first", async () => {
    const { answer } = await offer();
    await start();
    fireEvent.click(button()!);
    await installed();
    await answer("accepted");
    expect(apps().getByRole("status").textContent).toContain("It is installed.");
  });

  it("needs nothing from the bot", async () => {
    bot = { ...bot, android: null };
    await start();
    expect(steps()).not.toBeNull();
    expect(apps().queryByText(/shell_build/)).toBeNull();
    expect(apps().queryByRole("link")).toBeNull();
    expect(apps().queryByRole("button", { name: "Connect the app" })).toBeNull();
  });

  it("asks for the address with https on a page without, and has no button that can't work", async () => {
    const { jsdom } = globalThis as unknown as { jsdom: { reconfigure(to: { url: string }): void } };
    const before = window.location.href;
    jsdom.reconfigure({ url: "http://bot.example.ts.net:8080/" });
    try {
      localStorage.setItem(KEY, TOKEN);
      await start();
      expect(apps().getByText(/^That only works at an address with https/)).toBeTruthy();
      expect(button()).toBeNull();
      expect(steps()).toBeNull();
      expect(apps().queryByRole("button", { name: "Connect the app" })).toBeNull();
    } finally {
      localStorage.clear();
      jsdom.reconfigure({ url: before });
    }
  });

  it.each([PHONE, COMPUTER])("has nothing left to do in the app itself: %s", async (browser) => {
    agent = browser;
    standalone();
    await offer();
    await start();
    expect(apps().getByText(/^Installed from the browser\./)).toBeTruthy();
    expect(button()).toBeNull();
    expect(steps()).toBeNull();
    expect(apps().queryByRole("link")).toBeNull();
    expect(apps().queryByRole("button", { name: "Connect the app" })).toBeNull();
  });

  it.each([`${PHONE} OwnApp/1.0.0`, "Mozilla/5.0 (X11; Linux x86_64) Chrome/150.0 Safari/537.36 OwnApp/1.0.0"])(
    "is not for the downloaded apps: %s",
    async (inside) => {
      agent = inside;
      standalone();
      await offer();
      await start();
      expect(button()).toBeNull();
      expect(steps()).toBeNull();
      expect(apps().queryByText(/Installed from the browser/)).toBeNull();
      expect(apps().getByText("Version 1.0.0.")).toBeTruthy();
    },
  );
});

describe("a newer version of this app", () => {
  const page = (name: string) => `<!doctype html><script type="module" crossorigin src="./assets/${name}.js"></script>`;
  let tag: HTMLScriptElement;
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW * 1000 });
    // The one a built app is started with. This way it is not run.
    tag = new DOMParser().parseFromString(page("index-one"), "text/html").querySelector("script")!;
    document.head.append(document.adoptNode(tag));
    index = page("index-one");
  });
  afterEach(() => tag.remove());
  const front = () => act(async () => void window.dispatchEvent(new Event("focus")));
  const later = (minutes: number) => vi.setSystemTime(Date.now() + minutes * 60_000);
  const button = () => screen.queryByRole("button", { name: "New version" });

  it("is looked for when the page comes back, and not more often than every ten minutes", async () => {
    await start(homeHref());
    await front();
    expect(looked).toBe(0);
    later(11);
    await front();
    await front();
    expect(looked).toBe(1);
    expect(button()).toBeNull();
    index = page("index-two");
    later(5);
    await front();
    expect(looked).toBe(1);
    later(6);
    await front();
    expect(looked).toBe(2);
    await waitFor(() => expect(button()).not.toBeNull());
  });

  it("is there after a tap, and never by itself", async () => {
    // jsdom loads nothing again, and says that it was asked to.
    let reloads = 0;
    const { virtualConsole } = (globalThis as unknown as { jsdom: { virtualConsole: { on(name: string, then: (error: Error) => void): void } } }).jsdom;
    virtualConsole.on("jsdomError", ({ message }) => void (reloads += Number(message.includes("navigation"))));
    await start(homeHref());
    index = page("index-two");
    later(11);
    await front();
    await waitFor(() => expect(button()).not.toBeNull());
    later(60);
    await front();
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(reloads).toBe(0);
    // Known is known.
    expect(looked).toBe(1);
    fireEvent.click(button()!);
    expect(reloads).toBe(1);
  });

  it("is not made up when the bot can't be reached, or something else answers", async () => {
    await start(homeHref());
    for (const other of ["<html>Log in to this network</html>", ""]) {
      index = other;
      later(11);
      await front();
    }
    expect(looked).toBe(2);
    expect(button()).toBeNull();
  });
});

it("has an address of its own", () => {
  expect(parseRoute(devicesHref())).toEqual({ page: "devices" });
  expect(parseRoute("#/devices/more")).toEqual({ page: "unknown" });
});
