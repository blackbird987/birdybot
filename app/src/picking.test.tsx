import { act, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HomeResponse, ThreadSummary, ToClose, WaitingItem } from "../contract";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { BUSY_REPO, busyHome, repoPage } from "../fixtures/home";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { HOLD_MS } from "./lib/picking";
import { homeHref, repoHref, threadHref } from "./lib/router";
import { groupSessions } from "./lib/sessions";
import { computer } from "./test-media";

/** Several sessions at once: how you pick them, and what is done with them. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

interface Told {
  path: string;
  id: string;
  threads: ToClose[] | string[];
}
let told: Told[];
let home: HomeResponse;
let answer: (told: Told) => unknown;
/** Nobody answers. */
let gone: boolean;
/** An answer comes after this. */
let until: Promise<void>;

/** What the first rows of the inbox ask, one for each. */
const asks = groupSessions(busyHome).inbox.flatMap(({ waiting }) => waiting.slice(0, 1)) as (WaitingItem & { thread_id: string; target: string })[];
const [one, two, three] = asks as [(typeof asks)[0], (typeof asks)[0], (typeof asks)[0]];
const toClose = ({ thread_id: thread, target }: (typeof asks)[0]) => ({ thread, target });

beforeEach(() => {
  localStorage.clear();
  told = [];
  home = busyHome;
  gone = false;
  until = Promise.resolve();
  answer = ({ path, threads }) =>
    path === "sessions/close"
      ? { closed: (threads as ToClose[]).map((t) => t.thread), stayed: [], undo_until: NOW + 60 }
      : path === "sessions/close/undo"
        ? { back: [one.thread_id, two.thread_id] }
        : { put: threads, until: NOW + 3600, stayed: [] };
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const path = url.href.split("/api/v1/")[1]!;
    const reply = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init.method === "POST") {
      const asked = { path, ...(JSON.parse(String(init.body)) as Omit<Told, "path">) };
      told.push(asked);
      if (gone) throw new TypeError("Failed to fetch");
      await until;
      return reply(answer(asked));
    }
    if (path === "home") return reply(home);
    if (path === `repos/${BUSY_REPO}`) return reply(repoPage(BUSY_REPO));
    const [, id] = /^threads\/(\d+)\?/.exec(path) ?? [];
    const thread = id && (await fixtureData.thread(id, { limit: 5 }));
    return thread ? reply(thread) : reply({ error: { code: "not_found", message: "There is no such thing." } }, 404);
  });
});
afterEach(async () => {
  vi.useRealTimers();
  // Leaving the picking is a step back, and jsdom takes that a moment later.
  await act(() => new Promise<void>((done) => void window.setTimeout(done, 30)));
  vi.unstubAllGlobals();
});

async function start(hash = homeHref()) {
  history.replaceState(null, "", hash);
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  const { data, login } = createClient(createDevice());
  render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await screen.findAllByRole("heading", { level: 2, name: "Inbox" });
}

const inbox = () => within(screen.getByRole("region", { name: "Inbox" }));
/** The title of a row: what leads to it, or while picking what picks it. */
const link = ({ title }: { title: string }) => inbox().getAllByText(title)[0]!.closest("a")!;
const boxes = () => inbox().getAllByRole("checkbox");
const picking = () => screen.queryByRole("group", { name: "Picked sessions" });
const bar = () => within(picking()!);
const inBar = (name: string) => bar().getByRole<HTMLButtonElement>("button", { name });
const select = () => fireEvent.click(screen.getByRole("button", { name: "Select" }));
const note = () => screen.getAllByRole("status").map((status) => status.textContent).join(" ");
const news = () => act(async () => void window.dispatchEvent(new Event("online")));
const order = () => inbox().getAllByRole("heading", { level: 3 }).map((h) => h.textContent);

/** Which pointer it is does not get through by itself in jsdom. */
function press(on: Element, { type = "touch", ...more }: { type?: string; button?: number; ctrlKey?: boolean } = {}) {
  const event = createEvent.pointerDown(on, { button: 0, ...more });
  for (const [key, value] of Object.entries({ pointerType: type, isPrimary: true, clientX: 50, clientY: 50 })) {
    Object.defineProperty(event, key, { value });
  }
  fireEvent(on, event);
}
function drift(on: Element, to: number) {
  const event = createEvent.pointerMove(on);
  Object.defineProperty(event, "clientX", { value: 50 });
  Object.defineProperty(event, "clientY", { value: to });
  fireEvent(on, event);
}
const wait = (ms: number) => act(() => void vi.advanceTimersByTime(ms));
async function hold(on: Element, type?: string) {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  press(on, type === undefined ? {} : { type });
  wait(HOLD_MS);
  fireEvent.pointerUp(on);
  vi.useRealTimers();
}

describe("holding a row", () => {
  it("picks it, and the click that comes after does nothing", async () => {
    await start();
    const row = link(one);
    await hold(row);
    expect(bar().getAllByRole("status")[0]!.textContent).toBe("1 selected");
    fireEvent.click(row);
    expect(row.getAttribute("aria-checked")).toBe("true");
    expect(window.location.hash).toBe(homeHref());
    // From now on a tap is enough, and the same tap takes it back.
    fireEvent.click(link(two));
    expect(bar().getByText("2 selected")).toBeTruthy();
    fireEvent.click(row);
    expect(bar().getByText("1 selected")).toBeTruthy();
    expect(row.getAttribute("aria-checked")).toBe("false");
    // Holding one is a tap that takes long.
    await hold(row);
    expect(bar().getByText("2 selected")).toBeTruthy();
  });

  it("is nothing when you let go early, move, or press something else in the row", async () => {
    await start();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const row = link(one);
    const ends: (() => void)[] = [
      () => fireEvent.pointerUp(row),
      () => drift(row, 65),
      () => fireEvent.pointerCancel(row),
    ];
    for (const end of ends) {
      press(row);
      wait(HOLD_MS - 50);
      end();
      wait(HOLD_MS);
      expect(picking()).toBeNull();
    }
    press(screen.getAllByRole("button", { name: `Later: ${one.title}` })[0]!);
    wait(HOLD_MS);
    press(row, { type: "mouse", button: 2 });
    wait(HOLD_MS);
    press(row, { type: "mouse", ctrlKey: true });
    wait(HOLD_MS);
    expect(picking()).toBeNull();
    // A finger is never quite still.
    press(row);
    drift(row, 55);
    wait(HOLD_MS);
    expect(picking()).toBeTruthy();
  });

  it("keeps the browser's own menu away from a finger, and leaves it to a mouse", async () => {
    await start();
    const row = link(one);
    press(row);
    expect(fireEvent.contextMenu(row)).toBe(false);
    expect(fireEvent.dragStart(row)).toBe(false);
    fireEvent.pointerUp(row);
    press(row, { type: "mouse", button: 2 });
    expect(fireEvent.contextMenu(row)).toBe(true);
    press(row, { type: "mouse" });
    expect(fireEvent.contextMenu(row)).toBe(true);
    fireEvent.pointerUp(row);
  });
});

describe("the button for it", () => {
  it("makes every row a checkbox, also for the keyboard, and another tab is still possible", async () => {
    await start();
    select();
    expect(inBar("Close").disabled && inBar("Later").disabled).toBe(true);
    expect(boxes().every((box) => box.getAttribute("aria-checked") === "false")).toBe(true);
    const row = link(two);
    expect(fireEvent.keyDown(row, { key: " " })).toBe(false);
    expect(row.getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(row, { key: " ", repeat: true });
    expect(row.getAttribute("aria-checked")).toBe("true");
    expect(inBar("Close").disabled || inBar("Later").disabled).toBe(false);
    // jsdom goes nowhere for another tab, but the app leaves it to the browser.
    let left = false;
    const see = (event: Event) => {
      left = !event.defaultPrevented;
      event.preventDefault();
    };
    window.addEventListener("click", see, { once: true });
    fireEvent.click(row, { ctrlKey: true });
    expect(left).toBe(true);
    expect(row.getAttribute("aria-checked")).toBe("true");
    expect(row.getAttribute("href")).toBe(threadHref(two.thread_id));
  });

  it("is where the focus goes when you are done", async () => {
    await start();
    select();
    inBar("Cancel").focus();
    fireEvent.click(inBar("Cancel"));
    expect(picking()).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Select" }));
    expect(link(one).getAttribute("role")).toBeNull();
  });

  it("leaves alone what can not be closed or put off", async () => {
    await start(repoHref(BUSY_REPO));
    await screen.findByRole("heading", { name: "Pinned" });
    for (const fold of screen.getAllByRole("button", { expanded: false })) {
      if (/working|snoozed/.test(fold.textContent)) fireEvent.click(fold);
    }
    select();
    const page = groupSessions(repoPage(BUSY_REPO)!, repoPage(BUSY_REPO)!.threads, true);
    const pinned = within(screen.getByRole("heading", { name: "Pinned" }).closest("section")!);
    expect(pinned.getAllByRole("checkbox")).toHaveLength(page.pinned.length);
    const working = page.working[0]!;
    const title = (working.family?.parent ?? (working.thread as ThreadSummary)).title;
    const rows = screen.getAllByText(title).map((text) => text.closest("[inert]"));
    expect(page.working.length > 0 && rows.some(Boolean)).toBe(true);
    // The archive is no part of the list, so it is as it was.
    expect(screen.getByRole("button", { name: /^Archive/ }).closest("[inert]")).toBeNull();
  });
});

describe("while you pick", () => {
  it("the list stays as it was, and is up to date again after", async () => {
    await start();
    const before = order();
    select();
    home = { ...busyHome, waiting: busyHome.waiting.filter((item) => item.key !== one.key) };
    await news();
    expect(order()).toEqual(before);
    fireEvent.click(link(one));
    fireEvent.click(inBar("Cancel"));
    await waitFor(() => expect(order()).not.toEqual(before));
  });

  it("Back ends it and stays on the page, and so does Escape", async () => {
    await start();
    act(() => void (window.location.hash = threadHref(three.thread_id)));
    await screen.findByRole("heading", { level: 1, name: three.title });
    act(() => void (window.location.hash = homeHref()));
    await screen.findByRole("heading", { level: 2, name: "Inbox" });
    select();
    act(() => history.back());
    await waitFor(() => expect(picking()).toBeNull());
    expect(window.location.hash).toBe(homeHref());

    select();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(picking()).toBeNull();
    // And Back is the page before again, not something that is gone.
    await act(async () => void (await new Promise((done) => window.setTimeout(done, 30))));
    act(() => history.back());
    await screen.findByRole("heading", { level: 1, name: three.title });
  });

  it("another page ends it, and Back from there does not start it again", async () => {
    await start();
    select();
    act(() => void (window.location.hash = threadHref(three.thread_id)));
    await screen.findByRole("heading", { level: 1, name: three.title });
    expect(picking()).toBeNull();
    act(() => history.back());
    await screen.findByRole("heading", { level: 2, name: "Inbox" });
    await waitFor(() => expect((history.state as { step?: boolean }).step).toBeUndefined());
    expect(picking()).toBeNull();
  });

  it("a sheet closes before it with Escape", async () => {
    await start();
    select();
    fireEvent.click(link(one));
    fireEvent.click(inBar("Later"));
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(picking()).toBeTruthy();
  });

  it("next to the page, the bar is in the list, and a project has its own", async () => {
    computer();
    await start(repoHref(BUSY_REPO));
    const list = await screen.findByRole("navigation", { name: "Sessions" });
    await within(list).findByRole("region", { name: "Inbox" });
    fireEvent.click(within(list).getByRole("button", { name: "Select" }));
    expect(list.contains(picking())).toBe(true);
    const main = within(screen.getByRole("main"));
    expect(main.queryAllByRole("checkbox")).toHaveLength(0);
    fireEvent.click(await main.findByRole("button", { name: "Select" }));
    expect(list.contains(picking())).toBe(false);
    expect(within(list).queryAllByRole("checkbox")).toHaveLength(0);
    expect(main.getAllByRole("checkbox").length).toBeGreaterThan(0);
  });
});

describe("what is picked", () => {
  const pickTwo = async () => {
    await start();
    select();
    fireEvent.click(link(one));
    fireEvent.click(link(two));
  };

  it("is closed with one request, and one Undo", async () => {
    await pickTwo();
    fireEvent.click(inBar("Close"));
    await waitFor(() => expect(picking()).toBeNull());
    expect(told).toMatchObject([{ path: "sessions/close", threads: [toClose(one), toClose(two)] }]);
    expect(note()).toContain("2 sessions closed");
    expect(screen.getByRole("link", { name: /^Next: / }).getAttribute("href")).toBe(threadHref(three.thread_id));
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(note()).toContain("2 sessions open again"));
    expect(told[1]).toEqual({ path: "sessions/close/undo", id: told[0]!.id });
  });

  it("can still be undone when you go on to the next one", async () => {
    await pickTwo();
    fireEvent.click(inBar("Close"));
    fireEvent.click(await screen.findByRole("link", { name: /^Next: / }));
    await screen.findByRole("heading", { level: 1, name: three.title });
    expect(screen.queryByRole("link", { name: /^Next: / })).toBeNull();
    expect(note()).toContain("2 sessions closed");
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(note()).toContain("2 sessions open again"));
  });

  it("is not lost to the answer about others, that you did not wait for", async () => {
    let come = () => {};
    until = new Promise((done) => (come = done));
    await pickTwo();
    fireEvent.click(inBar("Close"));
    fireEvent.click(inBar("Cancel"));
    await act(() => new Promise<void>((done) => void window.setTimeout(done, 30)));
    select();
    fireEvent.click(link(three));
    come();
    await waitFor(() => expect(note()).toContain("2 sessions closed"));
    expect(bar().getByText("1 selected")).toBeTruthy();
  });

  it("is named with the reason when it stays", async () => {
    answer = () => ({
      closed: [one.thread_id], undo_until: NOW + 60,
      stayed: [{ thread: two.thread_id, title: two.title, why: "Its branch is not merged yet" }],
    });
    await pickTwo();
    fireEvent.click(inBar("Close"));
    await waitFor(() => expect(note()).toContain("1 session closed, 1 session stays open"));
    expect(note()).toContain(`${two.title}: its branch is not merged yet`);
  });

  it("is put off with one request", async () => {
    await pickTwo();
    fireEvent.click(inBar("Later"));
    const sheet = within(screen.getByRole("dialog"));
    expect(sheet.getByText("2 sessions")).toBeTruthy();
    expect(sheet.getByRole("button", { name: /^When my list is short/ })).toBeTruthy();
    fireEvent.click(sheet.getByRole("button", { name: /^In an hour|^In 1 hour|^1 hour|hour/ }));
    await waitFor(() => expect(picking()).toBeNull());
    expect(told).toMatchObject([{ path: "sessions/snooze", threads: [one.thread_id, two.thread_id] }]);
    expect(note()).toContain("2 sessions come back");
  });

  it("stays picked when no answer came, and another try is the same tap", async () => {
    await pickTwo();
    gone = true;
    fireEvent.click(inBar("Close"));
    await waitFor(() => expect(inBar("Close").disabled).toBe(false));
    expect(bar().getAllByRole("status").at(-1)!.textContent).not.toBe("");
    gone = false;
    fireEvent.click(inBar("Close"));
    await waitFor(() => expect(picking()).toBeNull());
    expect(told).toHaveLength(2);
    expect(told[1]).toEqual(told[0]);
  });
});
