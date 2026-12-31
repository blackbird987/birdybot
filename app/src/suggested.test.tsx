import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ThreadResponse } from "../contract";
import { fakeId, NO_ACTIONS, NOW, recorder } from "../fixtures/build";
import { busyHome, summaries } from "../fixtures/home";
import { settings } from "../fixtures/settings";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { homeHref, threadHref } from "./lib/router";

/** The reply an answer suggests, in the field where you write. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const TALK = summaries.find((t) => t.id === fakeId(399))!;
const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;
const GO = { id: "sug-1", text: "Go, and use the blue one" };
const NEXT = { id: "sug-2", text: "Go, and use the green one" };
const NAME = /^Suggested reply: /;
const MOVED_ON = "The conversation moved on since you wrote this. Send it now?";

type Told = Record<string, unknown>;
let told: Told[];
let page: Partial<ThreadResponse>;
let refuse: { status: number; code: string; message: string } | null;

function talk(): ThreadResponse {
  const r = recorder(TALK.id, 1);
  r.add(30, "inbound", "First question", {}, { actor: "owner", source: "user_message", msg: 901 });
  r.add(28, "result", "First answer.", { status: "completed", buttons: [] }, { msg: 903, run: "q-1" });
  r.add(28, "suggested", GO.text, { id: GO.id }, { run: "q-1" });
  return {
    thread: TALK, events: r.events, next_after: r.events.at(-1)!.id, has_more: false, has_earlier: false,
    latest_id: r.events.at(-1)!.id, log_started_at: null, live: null, resting: null,
    actions: NO_ACTIONS, item: null, family: null, waiting: [], interrupt: null, live_page: false, voice: true, files: [],
    settings: settings(), suggested: GO, ...page,
  };
}

beforeEach(() => {
  localStorage.clear();
  told = [];
  page = {};
  refuse = null;
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const path = url.href.split("/api/v1/")[1]!;
    const reply = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init.method === "POST") {
      told.push(JSON.parse(String(init.body)) as Told);
      if (refuse) return reply({ error: { code: refuse.code, message: refuse.message } }, refuse.status);
      return reply({ state: "sent", at: NOW, question: null, thread_id: TALK.id });
    }
    if (path === "home") return reply({ ...busyHome, families: [], waiting: [], resting: [], running: [] });
    if (path.startsWith(`threads/${TALK.id}?`)) return reply(talk());
    return reply({ error: { code: "not_found", message: "There is no such thing." } }, 404);
  });
});
afterEach(() => vi.unstubAllGlobals());

const field = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
const write = (text: string) => fireEvent.change(field(), { target: { value: text } });
const offer = () => screen.queryByRole<HTMLButtonElement>("button", { name: NAME });
const tap = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const news = () => act(async () => void window.dispatchEvent(new Event("online")));
async function open() {
  act(() => void (window.location.hash = threadHref(TALK.id)));
  await screen.findByText("First answer.");
}
async function enter() {
  history.replaceState(null, "", homeHref());
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  const { data, login } = createClient(createDevice());
  const shown = render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  await open();
  return shown;
}

describe("a suggested reply", () => {
  it("stands in the empty field and nowhere else, and is put in with one tap", async () => {
    await enter();
    expect(offer()!.getAttribute("aria-label")).toBe(`Suggested reply: ${GO.text}. Puts it in the message field`);
    expect(screen.getAllByText(GO.text)).toHaveLength(1);
    expect(field().value).toBe("");
    tap(NAME);
    expect(field().value).toBe(GO.text);
    expect(document.activeElement).toBe(field());
    expect(field().selectionStart).toBe(GO.text.length);
    expect(offer()).toBeNull();
    expect(told).toEqual([]);
  });

  it("goes with its id, also after you changed it", async () => {
    await enter();
    tap(NAME);
    write(`${GO.text}, please`);
    tap("Send");
    await waitFor(() => expect(told).toEqual([{ id: ID, text: `${GO.text}, please`, suggested: GO.id }]));
    await open();
    expect(offer()).toBeNull();
  });

  it("never replaces what you type, and is back when you wiped that", async () => {
    await enter();
    write("Wait");
    expect(offer()).toBeNull();
    expect(field().value).toBe("Wait");
    write("");
    expect(offer()).toBeTruthy();
    write("Something else");
    tap("Send");
    await waitFor(() => expect(told).toEqual([{ id: ID, text: "Something else" }]));
  });

  it("stays away after Write your own, and the next one is there again", async () => {
    const { unmount } = await enter();
    tap("Write your own");
    expect(offer()).toBeNull();
    expect(document.activeElement).toBe(field());
    unmount();
    await enter();
    expect(offer()).toBeNull();
    page = { suggested: NEXT };
    await news();
    await waitFor(() => expect(offer()!.textContent).toContain(NEXT.text));
  });

  it("is not there for a bot without them, or when there is none", async () => {
    page = { suggested: null };
    await enter();
    expect(offer()).toBeNull();
  });

  it("goes as your own words when you saw that the conversation went on", async () => {
    await enter();
    tap(NAME);
    page = { suggested: null };
    await news();
    tap("Send");
    await waitFor(() => expect(told).toEqual([{ id: ID, text: GO.text }]));
  });

  it("asks first when the conversation went on and you could not see that", async () => {
    await enter();
    tap(NAME);
    refuse = { status: 409, code: "stale", message: MOVED_ON };
    tap("Send");
    await waitFor(() => expect(told).toHaveLength(1));
    page = { suggested: null };
    await open();
    expect(await screen.findByText(MOVED_ON)).toBeTruthy();
    refuse = null;
    tap("Send it now");
    await waitFor(() => expect(told).toHaveLength(2));
    expect(told[0]).toEqual({ id: ID, text: GO.text, suggested: GO.id });
    expect(told[1]).toEqual({ id: told[0]!.id, text: GO.text });
  });
});
