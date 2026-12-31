import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { InterruptOffer, ThreadResponse, WaitingMessage } from "../contract";
import { fakeId, NO_ACTIONS, NOW, recorder } from "../fixtures/build";
import { busyHome, summaries } from "../fixtures/home";
import { settings } from "../fixtures/settings";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { GOES } from "./lib/outbox";
import { Refused } from "./lib/refused";
import { homeHref, threadHref } from "./lib/router";

/** Writing to a session that is at work, and what waits until it is done. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const TALK = summaries.find((t) => t.id === fakeId(399))!;
const TO = `threads/${TALK.id}`;
const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;
const LOST = "Build & ship ends at build and does not go on by itself.";
const FREE: InterruptOffer = { allowed: true, why: null, lost: [] };
const BREAKS: InterruptOffer = { allowed: true, why: null, lost: [LOST] };
const RELEASE: InterruptOffer = { allowed: false, why: "It is releasing now, and that can't stop halfway.", lost: [] };

type Told = { path: string } & Record<string, unknown>;
let told: Told[];
let page: Partial<ThreadResponse>;
let more: (r: ReturnType<typeof recorder>) => void;
let answer: (path: string, body: Told) => unknown;
let became: unknown;
let gone: boolean;
/** And not to anything else either. */
let offline: boolean;

const one = (id: string, text: string, own: Partial<WaitingMessage> = {}): WaitingMessage => ({
  id, revision: 0, since: NOW - 120, text, button: null, attachments: [], by: null, client_id: null, message_id: null,
  state: "waiting", can: ["send_now", "change", "cancel_waiting"], ...own,
});
const sent = () => ({ state: "sent", at: NOW, question: null, thread_id: TALK.id });

function talk(): ThreadResponse {
  const r = recorder(TALK.id, 1);
  r.add(30, "inbound", "First question", {}, { actor: "owner", source: "user_message", msg: 901 });
  r.add(28, "result", "First answer.", { status: "completed", buttons: [] }, { msg: 903, run: "q-1" });
  more(r);
  return {
    thread: TALK, events: r.events, next_after: r.events.at(-1)!.id, has_more: false, has_earlier: false,
    latest_id: r.events.at(-1)!.id, log_started_at: null, live: null, resting: null,
    actions: NO_ACTIONS, item: null, family: null, waiting: [], interrupt: FREE, live_page: false, voice: true, files: [],
    settings: settings(), ...page,
  };
}

beforeEach(() => {
  localStorage.clear();
  told = [];
  page = {};
  more = () => {};
  answer = sent;
  became = null;
  gone = offline = false;
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    if (offline || (gone && init.method === "POST")) throw new TypeError("Failed to fetch");
    const path = url.href.split("/api/v1/")[1]!;
    const reply = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init.method === "POST") {
      const body = { path, ...(JSON.parse(String(init.body)) as object) };
      told.push(body);
      try {
        return reply(answer(path, body));
      } catch (e) {
        if (!(e instanceof Refused)) throw e;
        return reply({ error: { code: e.code, message: e.said } }, e.status);
      }
    }
    if (path === "home") return reply({ ...busyHome, families: [], waiting: [], resting: [], running: [] });
    if (path.startsWith(`${TO}?`)) return reply(talk());
    if (path.startsWith("sends/") && became !== null) return reply(became);
    return reply({ error: { code: "not_found", message: "There is no such thing." } }, 404);
  });
});
afterEach(() => vi.unstubAllGlobals());

const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const noButton = (name: string | RegExp) => expect(screen.queryByRole("button", { name })).toBeNull();
const tap = (name: string | RegExp) => fireEvent.click(button(name));
const news = () => act(async () => void window.dispatchEvent(new Event("online")));
const field = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
const write = (text: string) => fireEvent.change(field(), { target: { value: text } });
const queue = () => screen.getByRole("region", { name: "Waiting until this is done" });
const cards = () => within(queue()).getAllByRole("listitem").filter((item) => item.hasAttribute("tabindex"));
const inCard = (n: number) => within(cards()[n]!);

async function enter() {
  history.replaceState(null, "", homeHref());
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  const { data, login } = createClient(createDevice());
  render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  await open();
}
async function open() {
  act(() => void (window.location.hash = threadHref(TALK.id)));
  await screen.findByText("First answer.");
}

describe("writing to a session that is at work", () => {
  it("has two ways to send, and waiting is the first", async () => {
    await enter();
    expect(button("Send").disabled).toBe(true);
    write("Look at the tides too");
    noButton("Send");
    const [first, second] = [button("Send after this"), button("Interrupt now")];
    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(first);
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/messages`, id: ID, text: "Look at the tides too" }]));
  });

  it("interrupts only when you say so", async () => {
    await enter();
    write("Stop, the other file");
    tap("Interrupt now");
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/messages`, id: ID, text: "Stop, the other file", interrupt: true }]));
  });

  it.each([{ ctrlKey: true }, { metaKey: true }])("waits with %o and Enter", async (keys) => {
    await enter();
    write("Later");
    fireEvent.keyDown(field(), { key: "Enter", ...keys });
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/messages`, id: ID, text: "Later" }]));
  });

  it("says before the tap what breaks", async () => {
    page = { interrupt: BREAKS };
    await enter();
    expect(screen.queryByText(new RegExp(LOST))).toBeNull();
    write("Now");
    expect(button("Interrupt now").getAttribute("aria-describedby")).toBe(screen.getByText(`If you interrupt: ${LOST}`).id);
  });

  it("only waits in a release, and says why", async () => {
    page = { interrupt: RELEASE };
    await enter();
    write("Now");
    expect(screen.getByText(RELEASE.why!)).toBeTruthy();
    expect(button("Send after this")).toBeTruthy();
    noButton("Interrupt now");
  });

  it("just sends when nothing runs, also with a bot that does not say", async () => {
    page = { interrupt: null };
    await enter();
    write("Hello");
    noButton("Send after this");
    tap("Send");
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/messages`, id: ID, text: "Hello" }]));
  });

  it("asks for the same with another try", async () => {
    await enter();
    offline = true;
    write("Stop");
    tap("Interrupt now");
    await screen.findByText(GOES);
    offline = false;
    tap("Try again");
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/messages`, id: ID, text: "Stop", interrupt: true }]));
  });

  it("interrupts nothing when it goes by itself", async () => {
    await enter();
    gone = true;
    write("Stop");
    tap("Interrupt now");
    await screen.findByText(GOES);
    gone = false;
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/messages`, id: ID, text: "Stop" }]));
  });
});

describe("what waits", () => {
  const two = [one("w-1", "First thing"), one("w-2", "Second thing", {
    attachments: [{ name: "map.pdf", size: 2048, kind: "file" }], by: "A guest", can: ["send_now", "cancel_waiting"],
  })];

  it("stands there with what can be done to it", async () => {
    page = { waiting: two };
    await enter();
    expect(cards()).toHaveLength(2);
    expect(cards()[0]!.textContent).toContain("First thing");
    expect(inCard(0).getAllByRole("button").map((b) => b.textContent)).toEqual(["Send now", "Change", "Cancel"]);
    expect(cards()[1]!.textContent).toContain("map.pdf");
    expect(cards()[1]!.textContent).toContain("Sent by A guest");
    expect(inCard(1).queryByRole("button", { name: "Change" })).toBeNull();
  });

  it("names a button that waits, and what the bot does by itself", async () => {
    page = { waiting: [one("w-1", "", { button: "review_code" }), one("w-2", "", { can: [] })] };
    await enter();
    expect(cards()[0]!.textContent).toMatch(/You tapped Review code/i);
    expect(cards()[1]!.textContent).toContain("The bot goes on by itself after this");
    expect(inCard(1).queryAllByRole("button")).toEqual([]);
  });

  it("sends the second one now, and asks nothing when nothing breaks", async () => {
    page = { waiting: two };
    await enter();
    fireEvent.click(inCard(1).getByRole("button", { name: "Send now" }));
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/action`, id: ID, action: "send_now", target: "w-2", message_id: null }]));
    page = { waiting: [{ ...two[1]!, state: "next", can: [] }, two[0]!] };
    await news();
    await waitFor(() => expect(cards()[0]!.textContent).toContain("Goes as soon as what runs now has stopped"));
    expect(inCard(1).getByRole("button", { name: "Send now" })).toBeTruthy();
  });

  it("asks first when something breaks", async () => {
    page = { waiting: two, interrupt: BREAKS };
    await enter();
    fireEvent.click(inCard(0).getByRole("button", { name: "Send now" }));
    expect(cards()[0]!.textContent).toContain(LOST);
    expect(told).toEqual([]);
    tap("Send it now");
    await waitFor(() => expect(told).toMatchObject([{ action: "send_now", target: "w-1" }]));
  });

  it("says why it can only wait", async () => {
    page = { waiting: [one("w-1", "First thing", { can: ["change", "cancel_waiting"] })], interrupt: RELEASE };
    await enter();
    expect(queue().textContent).toContain(RELEASE.why);
    expect(inCard(0).queryByRole("button", { name: "Send now" })).toBeNull();
  });

  it("gives the words back after Cancel, and names what went with them", async () => {
    page = { waiting: [one("w-1", "Measure it again", { attachments: [{ name: "map.pdf", size: 9, kind: "file" }] })] };
    await enter();
    write("Something else");
    tap("Cancel");
    await waitFor(() => expect(told).toMatchObject([{ action: "cancel_waiting", target: "w-1" }]));
    page = { waiting: [] };
    await news();
    await screen.findByText("Cancelled. The session did not get it.");
    expect(screen.getByText(/map\.pdf went with it\. Add it again/)).toBeTruthy();
    tap("Put it back in the field");
    expect(field().value).toBe("Something else\n\nMeasure it again");
    expect(document.activeElement).toBe(field());
    expect(screen.queryByText("Cancelled. The session did not get it.")).toBeNull();
  });

  it("says which one won when it had started already", async () => {
    page = { waiting: [one("w-1", "First thing")] };
    await enter();
    answer = () => {
      throw new Refused(409, "stale", "The session has started on this one.", null);
    };
    page = { waiting: [] };
    tap("Cancel");
    await screen.findByText("The session has started on this one.");
    expect(screen.queryByText("Cancelled. The session did not get it.")).toBeNull();
  });

  it("is there once, also right after sending it from here", async () => {
    await enter();
    write("Only once");
    tap("Send after this");
    await waitFor(() => expect(told).toHaveLength(1));
    await waitFor(() => expect(window.location.hash).toBe(homeHref()));
    const client_id = told[0]!.id as string;
    page = { waiting: [one("w-1", "Only once", { client_id })] };
    more = (r) => r.add(1, "inbound", "Only once", { client_id }, { actor: "owner", source: "user_message", msg: 905 });
    await open();
    await waitFor(() => expect(cards()).toHaveLength(1));
    expect(screen.getAllByText("Only once", { selector: "p" })).toHaveLength(1);
    // Typed in Discord there is no id of this app, and the log has the message all the same.
    page = { waiting: [one("w-1", "Only once", { message_id: fakeId(905) })] };
    more = (r) => r.add(1, "inbound", "Only once", {}, { actor: "owner", source: "user_message", msg: 905 });
    cleanup();
    await enter();
    expect(screen.getAllByText("Only once", { selector: "p" })).toHaveLength(1);
    page = { waiting: [] };
    await news();
    await waitFor(() => expect(screen.queryByRole("region", { name: "Waiting until this is done" })).toBeNull());
    expect(screen.getAllByText("Only once", { selector: "p" })).toHaveLength(1);
  });
});

describe("changing what waits", () => {
  const words = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "New words" });
  const change = (text: string) => {
    tap("Change");
    fireEvent.change(words(), { target: { value: text } });
    tap("Save");
  };
  beforeEach(() => {
    page = { waiting: [one("w-1", "Old words", { revision: 3 })] };
  });

  it("sends the new words with what they are for, and shows them", async () => {
    await enter();
    tap("Change");
    expect(words().value).toBe("Old words");
    expect(document.activeElement).toBe(words());
    fireEvent.change(words(), { target: { value: "  " } });
    expect(button("Save").disabled).toBe(true);
    fireEvent.change(words(), { target: { value: "New ones" } });
    fireEvent.keyDown(words(), { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/waiting/w-1`, id: ID, text: "New ones", revision: 3 }]));
    await waitFor(() => expect(cards()[0]!.textContent).toContain("New ones"));
    expect(document.activeElement).toBe(cards()[0]);
    page = { waiting: [one("w-1", "New ones", { revision: 4 })] };
    await news();
    expect(queue().textContent).not.toContain("Old words");
    // Nothing of it stands somewhere else as a message that was sent.
    expect(screen.queryByRole("region", { name: "Sent from here" })).toBeNull();
  });

  it("sends nothing when they stay the same", async () => {
    await enter();
    change("Old words ");
    tap("Change");
    fireEvent.keyDown(words(), { key: "Escape" });
    expect(told).toEqual([]);
    expect(queue().textContent).toContain("Old words");
  });

  it("asks about a secret in them, on the card itself", async () => {
    const question = { hold: "h-1", text: "Is this a key?", choices: ["secret", "not_secret"] };
    answer = (path) => (path.endsWith("/answer") ? sent() : { state: "held", at: null, question, thread_id: TALK.id });
    await enter();
    became = { state: "held", at: null, question, thread_id: TALK.id };
    page = { waiting: [one("w-1", "Old words", { revision: 3, state: "changing", can: ["cancel_waiting"] })] };
    change("Use abc123");
    await screen.findByText("Is this a key?");
    expect(within(queue()).getByRole("button", { name: "Not a secret" })).toBeTruthy();
    expect(within(queue()).getByRole("button", { name: "Cancel" })).toBeTruthy();
    became = sent();
    page = { waiting: [one("w-1", "Use abc123", { revision: 4 })] };
    tap("Not a secret");
    await waitFor(() => expect(told[1]).toMatchObject({ choice: "not_secret", hold: "h-1" }));
    await news();
    await waitFor(() => expect(inCard(0).getByRole("button", { name: "Change" })).toBeTruthy());
    expect(screen.queryByText("Is this a key?")).toBeNull();
  });

  it("keeps new words that came too late", async () => {
    await enter();
    answer = () => {
      throw new Refused(409, "stale", "The session has started on this one.", null);
    };
    page = { waiting: [] };
    change("New ones");
    await screen.findByText("The session has started on this one.");
    noButton("Try again");
    tap("Put it back in the field");
    expect(field().value).toBe("New ones");
    expect(screen.queryByText("The session has started on this one.")).toBeNull();
  });

  it("keeps what you are typing when it starts meanwhile", async () => {
    await enter();
    tap("Change");
    fireEvent.change(words(), { target: { value: "Half a thou" } });
    page = { waiting: [] };
    await news();
    await screen.findByText(/can't be changed any more/);
    tap("Put it back in the field");
    expect(field().value).toBe("Half a thou");
  });

  it("asks for the same once more when nobody answered", async () => {
    await enter();
    gone = true;
    change("New ones");
    await screen.findByText(GOES);
    gone = false;
    tap("Try again");
    await waitFor(() => expect(told).toEqual([{ path: `${TO}/waiting/w-1`, id: ID, text: "New ones", revision: 3 }]));
  });
});
