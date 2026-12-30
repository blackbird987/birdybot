import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ThreadEvent } from "../contract";
import { fixtureData } from "../fixtures/client";
import { MAIN_THREAD, mainThread } from "../fixtures/main-thread";
import { App } from "./app";
import { createClient } from "./lib/client";
import { type AppData, DataContext } from "./lib/data";
import { createDevice } from "./lib/login";
import { Refused } from "./lib/refused";
import { homeHref, type PicturePlace, threadHref } from "./lib/router";
import { SHOWN_CHARS } from "./lib/sent-files";

/** Files that came out of a session: to read, to save, and where that is not possible. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const EVENT = (mainThread.events as ThreadEvent[]).find((e) => JSON.stringify(e.data).includes("westkade-2026.csv"))!.id;
const [CSV, DOCX] = [1, 2];
let asked: PicturePlace[];
let answer: () => Promise<Blob>;
/** What was handed to the browser to save: under which name, and what is in it. */
let saved: { name: string; blob: Blob }[];
let agent: string;

beforeEach(() => {
  [asked, saved, agent] = [[], [], "Mozilla/5.0 (X11; Linux x86_64) Chrome/140.0"];
  answer = async () => new Blob(["day,level\n<script>alert(1)</script>\n"], { type: "text/plain" });
  vi.spyOn(navigator, "userAgent", "get").mockImplementation(() => agent);
  const urls = new Map<string, Blob>();
  vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => {
    urls.set(`blob:${urls.size}`, blob as Blob);
    return `blob:${urls.size - 1}`;
  });
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    saved.push({ name: this.download, blob: urls.get(this.href)! });
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const settle = () => act(() => new Promise((done) => setTimeout(done, 30)));
async function open() {
  history.replaceState(null, "", homeHref());
  history.pushState(null, "", threadHref(MAIN_THREAD));
  const file: AppData["file"] = (_thread, place) => {
    asked.push(place);
    return answer();
  };
  const { container } = render(
    <DataContext value={{ ...fixtureData, file }}>
      <App />
    </DataContext>,
  );
  await screen.findByRole("heading", { level: 1 });
  for (let next; (next = container.querySelector("main button[aria-expanded=false]")); ) fireEvent.click(next);
  await settle();
}
const csv = () => screen.getByRole("button", { name: /^westkade-2026\.csv/ });
const docx = () => screen.getByRole("button", { name: /^Save sluice-report\.docx/ });
const sheet = () => screen.getByRole("dialog", { name: "westkade-2026.csv" });

describe("a text", () => {
  it("is asked for once it is opened, and shown as plain text", async () => {
    await open();
    expect(asked).toEqual([]);
    fireEvent.click(csv());
    expect(within(sheet()).getByRole("status").textContent).toContain("Loading the file");
    const text = await within(sheet()).findByLabelText("What is in the file");
    expect(asked).toEqual([{ event: EVENT, at: CSV }]);
    expect(text.textContent).toBe("day,level\n<script>alert(1)</script>\n");
    expect(text.children.length).toBe(0);
  });

  it("is not asked for again when it is opened again", async () => {
    await open();
    fireEvent.click(csv());
    await within(sheet()).findByLabelText("What is in the file");
    fireEvent.click(within(sheet()).getByRole("button", { name: "Close" }));
    fireEvent.click(csv());
    expect(within(sheet()).getByLabelText("What is in the file")).toBeTruthy();
    expect(asked.length).toBe(1);
  });

  it("can be saved under its own name", async () => {
    await open();
    fireEvent.click(csv());
    fireEvent.click(await within(sheet()).findByRole("button", { name: "Save" }));
    expect(saved.map(({ name }) => name)).toEqual(["westkade-2026.csv"]);
    expect(await saved[0]!.blob.text()).toContain("day,level");
  });

  it("shows only the beginning of a very long one, and says so", async () => {
    answer = async () => new Blob(["x".repeat(SHOWN_CHARS + 5)]);
    await open();
    fireEvent.click(csv());
    const text = await within(sheet()).findByLabelText("What is in the file");
    expect(text.textContent!.length).toBe(SHOWN_CHARS);
    expect(sheet().textContent).toContain("This is the beginning.");
  });

  it("says so when it is empty", async () => {
    answer = async () => new Blob([]);
    await open();
    fireEvent.click(csv());
    expect(await within(sheet()).findByText("This file is empty.")).toBeTruthy();
  });

  it("says why it is not there, and can be asked for again unless it is gone", async () => {
    answer = () => Promise.reject(new TypeError("Failed to fetch"));
    await open();
    fireEvent.click(csv());
    expect((await within(sheet()).findByRole("alert")).textContent).toContain("This file could not be loaded.");
    answer = () => Promise.reject(new Refused(410, "not_found", "This file is not kept any more.", null));
    fireEvent.click(within(sheet()).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(within(sheet()).getByRole("alert").textContent).toBe("This file is not kept any more."));
  });
});

describe("any other file", () => {
  it("is saved with a tap, and does not open here", async () => {
    await open();
    fireEvent.click(docx());
    await waitFor(() => expect(saved.map(({ name }) => name)).toEqual(["sluice-report.docx"]));
    expect(asked).toEqual([{ event: EVENT, at: DOCX }]);
  });

  it("says why when that did not work, and goes again with the next tap", async () => {
    answer = () => Promise.reject(new Refused(503, "unavailable", "Discord does not answer.", null));
    await open();
    fireEvent.click(docx());
    expect(await screen.findByText("Discord does not answer.")).toBeTruthy();
    answer = async () => new Blob(["PK"]);
    fireEvent.click(docx());
    await waitFor(() => expect(saved.length).toBe(1));
    expect(screen.queryByText("Discord does not answer.")).toBeNull();
  });

  it("is only a name when the bot has no way to it", async () => {
    await open();
    expect(screen.getByText("from-before.log")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /from-before/ })).toBeNull();
  });
});

it("says in the installed apps where to go to save, and still opens a text", async () => {
  agent = "Mozilla/5.0 (Linux; Android 16) Chrome/140.0 OwnApp/1.2.0";
  await open();
  expect(screen.queryByRole("button", { name: /sluice-report/ })).toBeNull();
  expect(screen.getByText("To save it, open your bot in the browser.")).toBeTruthy();
  fireEvent.click(csv());
  await within(sheet()).findByLabelText("What is in the file");
  expect(within(sheet()).queryByRole("button", { name: "Save" })).toBeNull();
  expect(within(sheet()).getByRole("button", { name: "Copy all of it" })).toBeTruthy();
});

it("asks the bot as this device, by thread, message and place", async () => {
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  const calls: [string, string | null][] = [];
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    calls.push([url.pathname, new Headers(init.headers).get("authorization")]);
    return url.pathname.endsWith("/9")
      ? new Response(JSON.stringify({ error: { code: "not_found", message: "There is no file here." } }), { status: 404 })
      : new Response("words");
  });
  const { data } = createClient(createDevice());
  expect(await (await data.file("9", { event: 41, at: 2 })).text()).toBe("words");
  expect(calls).toEqual([["/api/v1/threads/9/events/41/files/2", "Bearer a-token-of-an-invented-phone"]]);
  await expect(data.file("9", { event: 41, at: 9 })).rejects.toMatchObject({ status: 404, said: "There is no file here." });
  vi.unstubAllGlobals();
});
