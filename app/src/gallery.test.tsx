import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ThreadEvent, ThreadResponse } from "../contract";
import { recorder } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { MAIN_THREAD, mainThread } from "../fixtures/main-thread";
import { OLD_THREAD } from "../fixtures/home";
import { ODD_THREAD, oddThread } from "../fixtures/odd-thread";
import { sketches } from "../fixtures/pictures";
import { App } from "./app";
import { createClient } from "./lib/client";
import { type AppData, DataContext } from "./lib/data";
import { createDevice } from "./lib/login";
import { Refused } from "./lib/refused";
import { homeHref, type PicturePlace, pictureHref, threadHref } from "./lib/router";

/** The pictures of a conversation: in it, and over the whole screen. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();
// jsdom only knows pointers of its own.
Element.prototype.setPointerCapture = vi.fn();

const eventWith = ({ events }: ThreadResponse, name: string) =>
  events.find((e) => JSON.stringify(e.data).includes(name))!.id;
const ASKED = eventWith(mainThread, "westkade-chart.png");
const FOUR = eventWith(mainThread, "noordhaven.png");
const LOST = eventWith(oddThread, "lantern.jpg");

/** What was asked for, and the addresses that are in use. */
let asked: PicturePlace[];
let urls: Set<string>;

const get: AppData["picture"] = (thread, place) => {
  asked.push(place);
  return fixtureData.picture(thread, place);
};

beforeEach(() => {
  asked = [];
  urls = new Set();
  let nr = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => {
    urls.add(`blob:${++nr}`);
    return `blob:${nr}`;
  });
  vi.spyOn(URL, "revokeObjectURL").mockImplementation((url) => void urls.delete(url));
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const settle = () => act(() => new Promise((done) => setTimeout(done, 30)));
async function open(hash: string, data: Partial<AppData> = {}) {
  history.replaceState(null, "", homeHref());
  history.pushState(null, "", hash);
  const { container } = render(
    <DataContext value={{ ...fixtureData, picture: get, ...data }}>
      <App />
    </DataContext>,
  );
  await screen.findByRole("heading", { level: 1 });
  // Earlier questions are folded, and what is in them loads nothing.
  for (let next; (next = container.querySelector("main button[aria-expanded=false]")); ) fireEvent.click(next);
  await settle();
  return container;
}
/** The message something is in, with the words next to it. */
const messageOf = (element: HTMLElement) => element.closest<HTMLElement>(".space-y-\\[1\\.125rem\\] > *")!;
const tile = (name: string | RegExp) => screen.getByRole("link", { name });
const image = (of: HTMLElement) => of.querySelector("img");
const viewer = () => screen.queryByRole("dialog", { name: "Picture" });
const inViewer = () => within(viewer()!);
const big = () => inViewer().queryByRole<HTMLImageElement>("img");
const press = (name: string) => fireEvent.click(inViewer().getByRole("button", { name }));
const isOpen = (at: number) => expect(window.location.hash).toBe(pictureHref(MAIN_THREAD, { event: FOUR, at }));
const four = "Picture 1 of 4: noordhaven.png";
async function closed(thread = MAIN_THREAD) {
  await waitFor(() => expect(viewer()).toBeNull());
  expect(window.location.hash).toBe(threadHref(thread));
}

describe("in the conversation", () => {
  it("is in the message it came with, and says what it shows", async () => {
    const container = await open(threadHref(MAIN_THREAD));
    const own = tile("Picture: westkade-chart.png");
    expect(messageOf(own).textContent).toContain("reads an hour late since the clocks changed");
    expect(image(own)?.src).toMatch(/^blob:/);
    // A file that is no picture is still a row, and a picture is none.
    expect(container.textContent).toContain("westkade-2026.csv");
    expect(container.textContent).not.toContain("clock-change-before-after.png");
    expect(tile("Picture: Tide chart an hour off")).toBeTruthy();
  });

  it("is next to the answer it was posted for, and not in the steps before it", async () => {
    await open(threadHref(MAIN_THREAD));
    const answer = tile(four).closest("article")!;
    expect(within(answer).getAllByRole("link", { name: /^Picture \d of 4/ })).toHaveLength(4);
    expect(answer.closest("section[aria-label=Steps]")).toBeNull();
    expect(answer.textContent).toContain("The other four stations, on the same day");
  });

  it("keeps its room free from the start", async () => {
    let arrive: (picture: Blob) => void = () => {};
    await open(threadHref(MAIN_THREAD), { picture: () => new Promise((done) => (arrive = done)) });
    const link = tile("Picture: westkade-chart.png");
    expect(image(link)).toBeNull();
    const before = link.style.cssText;
    expect(before).toContain("aspect-ratio");
    arrive(new Blob(["x"]));
    await settle();
    expect(link.style.cssText).toBe(before);
  });

  it("is only loaded when it comes near the screen, and let go of with the page", async () => {
    const seen = new Map<Element, (entries: { isIntersecting: boolean }[]) => void>();
    vi.stubGlobal("IntersectionObserver", class {
      readonly #tell;
      constructor(tell: (entries: { isIntersecting: boolean }[]) => void) {
        this.#tell = tell;
      }
      observe(element: Element) {
        seen.set(element, this.#tell);
      }
      disconnect() {}
    });
    await open(threadHref(MAIN_THREAD));
    expect(asked).toEqual([]);
    const link = tile("Picture: westkade-chart.png");
    act(() => seen.get(link)!([{ isIntersecting: false }]));
    expect(asked).toEqual([]);
    act(() => seen.get(link)!([{ isIntersecting: true }]));
    await waitFor(() => expect(image(link)).not.toBeNull());
    expect(asked).toEqual([{ event: ASKED, at: 0 }]);
    expect(urls.size).toBe(1);
    cleanup();
    expect(urls.size).toBe(0);
  });

  it("says so when the bot has no copy, and points nowhere else", async () => {
    await open(threadHref(ODD_THREAD));
    const link = tile(/^Picture: lantern\.jpg\. The bot has no copy of this picture/);
    expect(link.textContent).toContain("the message does not have it any more");
    expect(link.getAttribute("href")).toBe(pictureHref(ODD_THREAD, { event: LOST, at: 0 }));
    expect(within(messageOf(link)).queryByRole("link", { name: /Discord$/ })).toBeNull();
    asked = [];
    fireEvent.click(link);
    await settle();
    // Asking for it again would not help, so only opening it does.
    expect(asked).toHaveLength(1);
    expect(inViewer().getByRole("alert").textContent).toContain("no copy");
    expect(inViewer().queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("names a message that is nothing but pictures", async () => {
    const r = recorder(MAIN_THREAD, 100);
    r.add(9, "inbound", "", { attachments: ["a.png", "b.png"], pictures: sketches("north", "east") }, { actor: "owner", source: "user_message", msg: 1 });
    r.add(8, "result", "Two harbours.", { status: "completed" }, { msg: 2, run: "q-1" });
    r.add(7, "inbound", "And now?", {}, { actor: "owner", source: "user_message", msg: 3 });
    r.add(6, "result", "Nothing.", { status: "completed" }, { msg: 4, run: "q-2" });
    const container = await open(threadHref(MAIN_THREAD), {
      thread: async () => ({ ...mainThread, events: r.events, live: null }),
    });
    expect(container.textContent).toContain("2 pictures");
    expect(container.textContent).not.toContain("A message without text");
  });
});

describe("over the whole screen", () => {
  it("knows the pictures of a check that found nothing new too", async () => {
    const events = mainThread.events.map((e) => (e.id === FOUR ? { ...e, instance_id: "q-77" } : e));
    const last = events.at(-1)!;
    const verdict = { ...last, id: last.id + 1, kind: "nothing_new", body: "", instance_id: "q-77", data: { runs: ["q-77"] } } as ThreadEvent;
    const thread = async () => ({ ...mainThread, events: [...events, verdict] });
    await open(pictureHref(MAIN_THREAD, { event: FOUR, at: 0 }), { thread });
    await waitFor(() => expect(big()?.alt).toBe(four));
  });

  it("opens with a tap, with its caption, and closes with its button", async () => {
    await open(threadHref(MAIN_THREAD));
    fireEvent.click(tile(four));
    await waitFor(() => expect(big()?.alt).toBe(four));
    isOpen(0);
    expect(viewer()!.textContent).toContain("The other four stations, on the same day");
    press("Close");
    await closed();
    expect(image(tile(four))).not.toBeNull();
  });

  it.each([
    ["Back", () => history.back()],
    ["Escape", () => fireEvent(viewer()!, new Event("cancel", { cancelable: true }))],
  ])("closes with %s", async (_, leave) => {
    await open(threadHref(MAIN_THREAD));
    fireEvent.click(tile(four));
    await waitFor(() => expect(viewer()).not.toBeNull());
    leave();
    await closed();
  });

  it("opens by its address, and closes to the thread", async () => {
    await open(pictureHref(MAIN_THREAD, { event: FOUR, at: 2 }));
    await waitFor(() => expect(big()?.alt).toBe("Picture 3 of 4: zandplaat.png"));
    press("Close");
    await closed();
  });

  it("goes along the pictures of its message, and one Back leaves", async () => {
    await open(threadHref(MAIN_THREAD));
    fireEvent.click(tile(four));
    await waitFor(() => expect(big()).not.toBeNull());
    expect(inViewer().getByRole<HTMLButtonElement>("button", { name: "Previous picture" }).disabled).toBe(true);
    press("Next picture");
    await waitFor(() => expect(big()?.alt).toBe("Picture 2 of 4: oosterwad.png"));
    fireEvent.keyDown(window, { key: "ArrowRight" });
    fireEvent.keyDown(window, { key: "ArrowRight" });
    await waitFor(() => expect(big()?.alt).toBe("Picture 4 of 4: all-stations.png"));
    fireEvent.keyDown(window, { key: "ArrowRight" });
    isOpen(3);
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    await waitFor(() => isOpen(2));
    history.back();
    await closed();
  });

  it("zooms with its buttons and keys, and the next one starts whole", async () => {
    await open(pictureHref(MAIN_THREAD, { event: FOUR, at: 0 }));
    await waitFor(() => expect(big()).not.toBeNull());
    const scale = () => Number(/scale\((.+)\)/.exec(big()!.style.transform)![1]);
    const out = inViewer().getByRole<HTMLButtonElement>("button", { name: "Zoom out" });
    expect([scale(), out.disabled]).toEqual([1, true]);
    press("Zoom in");
    expect([scale(), out.disabled]).toEqual([1.6, false]);
    fireEvent.keyDown(window, { key: "+" });
    expect(scale()).toBeCloseTo(2.56);
    // While it is larger than the screen the arrows move it.
    fireEvent.keyDown(window, { key: "ArrowRight" });
    isOpen(0);
    fireEvent.keyDown(window, { key: "0" });
    expect(scale()).toBe(1);
    press("Zoom in");
    press("Next picture");
    await waitFor(() => expect(big()?.alt).toContain("oosterwad.png"));
    expect(scale()).toBe(1);
  });

  it("goes to the next one with a finger, and closer with two taps", async () => {
    await open(pictureHref(MAIN_THREAD, { event: FOUR, at: 0 }));
    await waitFor(() => expect(big()).not.toBeNull());
    const finger = (type: string, x: number, y = 0) =>
      fireEvent(big()!, new MouseEvent(type, { bubbles: true, clientX: x, clientY: y }));
    const drag = (x: number, y = 0) => {
      finger("pointerdown", 200, 200);
      finger("pointermove", 200 + x, 200 + y);
      finger("pointerup", 200 + x, 200 + y);
    };
    drag(-20, -200);
    isOpen(0);
    drag(-120, 10);
    await waitFor(() => isOpen(1));
    await waitFor(() => expect(big()?.alt).toContain("oosterwad.png"));
    drag(0);
    drag(2);
    expect(big()!.style.transform).toContain("scale(2.5)");
    drag(0);
    drag(2);
    expect(big()!.style.transform).toContain("scale(1)");
  });

  it("offers to try again when it did not come for now", async () => {
    let fails = true;
    await open(pictureHref(MAIN_THREAD, { event: FOUR, at: 0 }), {
      picture: (...of) =>
        fails ? Promise.reject(new Refused(503, "unavailable", "The bot can't get this picture right now. Try again in a moment.", null)) : get(...of),
    });
    expect(inViewer().getByRole("alert").textContent).toContain("Try again in a moment.");
    fails = false;
    // A click goes to whatever holds the pointer, so the button must keep it.
    const capture = vi.mocked(Element.prototype.setPointerCapture).mockClear();
    const again = inViewer().getByRole("button", { name: "Try again" });
    fireEvent.pointerDown(again, { pointerId: 1, button: 0 });
    expect(capture).not.toHaveBeenCalled();
    fireEvent.pointerDown(again.parentElement!, { pointerId: 2, button: 0 });
    expect(capture).toHaveBeenCalledOnce();
    press("Try again");
    await waitFor(() => expect(big()).not.toBeNull());
  });

  it("shows one from before the log, by its message", async () => {
    await open(threadHref(OLD_THREAD));
    fireEvent.click(tile("Picture 2 of 2"));
    await waitFor(() => expect(big()?.alt).toBe("Picture 2 of 2"));
    expect(typeof asked.at(-1)!.event).toBe("string");
    expect(window.location.hash).toBe(pictureHref(OLD_THREAD, asked.at(-1)!));
    press("Close");
    await closed(OLD_THREAD);
  });

  it("shows one of an earlier page too, and says when it is nothing the browser can draw", async () => {
    await open(pictureHref(MAIN_THREAD, { event: 7, at: 1 }), { picture: async () => new Blob(["?"]) });
    await waitFor(() => expect(big()?.alt).toBe("Picture"));
    fireEvent.error(big()!);
    expect(inViewer().getByRole("alert").textContent).toBe("This browser can't show this picture.");
  });
});

describe("how it is asked for", () => {
  it("is as this device, by its place, and may stay in the browser", async () => {
    localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
    const calls: [string, RequestInit][] = [];
    let answer = new Response("bytes", { headers: { Date: new Date(0).toUTCString() } });
    vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
      calls.push([url.href, init]);
      return answer;
    });
    const { data } = createClient(createDevice());
    const clock = data.now();
    expect((await data.picture("9", { event: 41, at: 2 })).size).toBe(5);
    const [[url, init]] = calls as [[string, RequestInit]];
    expect(url).toBe(new URL("api/v1/threads/9/events/41/pictures/2", document.baseURI).href);
    expect(init).toMatchObject({ cache: "default", credentials: "omit", headers: { Authorization: "Bearer a-token-of-an-invented-phone" } });
    // One that was kept for hours says nothing about what time it is there.
    expect(Math.abs(data.now() - clock)).toBeLessThan(60);

    await data.picture("9", { event: "77", at: 0 }).catch(() => null);
    expect(calls.at(-1)![0]).toBe(new URL("api/v1/threads/9/older/77/0", document.baseURI).href);

    answer = new Response(JSON.stringify({ error: { code: "not_found", message: "There is no picture here." } }), { status: 404 });
    await expect(data.picture("9", { event: 41, at: 9 })).rejects.toMatchObject({ status: 404, said: "There is no picture here." });
    localStorage.clear();
  });
});
