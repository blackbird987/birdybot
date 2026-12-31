import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ThreadResponse } from "../contract";
import { fakeId, NO_ACTIONS, NOW, recorder } from "../fixtures/build";
import { busyHome, summaries } from "../fixtures/home";
import { settings } from "../fixtures/settings";
import { App } from "./app";
import { AnswerText } from "./components/markdown";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { nameOf, type Piece, PiecesContext } from "./lib/pieces";
import { homeHref, threadHref } from "./lib/router";
import { fakeIndexedDB, fakeMicrophone } from "./test-voice";

/** Saying something about parts of an answer. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const TALK = summaries.find((t) => t.id === fakeId(399))!;
const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;
const WHOLE = readFileSync("fixtures/texts/whole.md", "utf8");
const ANSWER = `The page works on a phone now.

- The weeks are **one column**
- The date picker is the old one
  - it still needs a label
- [The plan](https://example.org/plan) has the rest

> [!NOTE]
> Nothing is merged yet.

\`\`\`sh
make page
\`\`\``;

type Told = Record<string, unknown>;
let told: Told[];
let page: Partial<ThreadResponse>;
let refuse: { status: number; code: string; message: string } | null;
let another: boolean;

function talk(): ThreadResponse {
  const r = recorder(TALK.id, 1);
  r.add(30, "inbound", "First question", {}, { actor: "owner", source: "user_message", msg: 901 });
  r.add(28, "result", ANSWER, { status: "completed", buttons: [] }, { msg: 903, run: "q-1" });
  if (another) r.add(20, "result", "It is merged.", { status: "completed", buttons: [] }, { msg: 905, run: "q-2" });
  return {
    thread: TALK, events: r.events, next_after: r.events.at(-1)!.id, has_more: false, has_earlier: false,
    latest_id: r.events.at(-1)!.id, log_started_at: null, live: null, resting: null,
    actions: NO_ACTIONS, item: null, family: null, waiting: [], interrupt: null, live_page: false, voice: true, files: [],
    settings: settings(), suggested: null, ...page,
  };
}
const answerId = () => talk().events.find((event) => event.kind === "result")!.id;

beforeEach(() => {
  localStorage.clear();
  told = [];
  page = {};
  refuse = null;
  another = false;
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const path = url.href.split("/api/v1/")[1]!;
    const reply = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init.method === "POST") {
      const form = init.body instanceof FormData ? [...init.body] : null;
      const said = form ? await (form[0]![1] as File).text() : String(init.body);
      told.push({ ...(JSON.parse(said) as Told), ...(form && { sounds: form.length - 1 }) });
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
const remark = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Remark on this" });
const marking = () => screen.queryByRole("heading", { name: "Remark on this" }) !== null;
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const news = () => act(async () => void window.dispatchEvent(new Event("online")));

/** A finger that comes down and goes up again. */
function tap(element: Element, { moved = 0, held = 50, pointerType = "mouse" } = {}) {
  const down = new MouseEvent("pointerdown", { bubbles: true, clientX: 10, clientY: 10 });
  Object.defineProperty(down, "pointerType", { value: pointerType });
  const up = new MouseEvent("click", { bubbles: true, cancelable: true, clientX: 10 + moved, clientY: 10 });
  Object.defineProperty(up, "timeStamp", { value: down.timeStamp + held });
  fireEvent(element, down);
  fireEvent(element, up);
}
function say(text: string) {
  fireEvent.change(remark(), { target: { value: text } });
  press("Add remark");
}
async function open() {
  act(() => void (window.location.hash = threadHref(TALK.id)));
  await screen.findByText("one column");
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

describe("the pieces of an answer", () => {
  it("are what the session wrote, letter for letter", () => {
    const got: Piece[] = [];
    render(
      <PiecesContext value={{ marked: null, picking: true, tap: (piece) => got.push(piece), under: () => null }}>
        <AnswerText id="e1" text={WHOLE} />
      </PiecesContext>,
    );
    // The folded parts too.
    for (const row of screen.getAllByRole("button", { expanded: false })) fireEvent.click(row);
    for (const button of screen.getAllByRole("button", { name: /^Remark on: / })) fireEvent.click(button);
    const texts = got.map(({ text }) => text);
    for (const { from, text } of got) expect(WHOLE.startsWith(text, from)).toBe(true);
    expect(texts[0]).toBe(WHOLE.split("\n")[0]);
    expect(texts).toContain("- The front half\n  - tide tables for both harbours\n  - the moon, one page for each season");
    expect(texts.find((text) => text.startsWith("> [!IMPORTANT]"))).toMatch(/both until Friday\.$/);
    expect(texts.find((text) => text.startsWith("| Paper"))).toMatch(/262 \|$/);
    expect(texts.find((text) => text.startsWith("```bash"))).toBe('```bash\nmake booklet PAPER="matt"\n```');
    // The titles are the rows that open, but for the part that does not fold. Everything else is there once.
    expect(texts.filter((text) => text.startsWith("#"))).toEqual(["## What to look out for"]);
    expect(new Set(got.map(({ from }) => from)).size).toBe(got.length);
    const left = got.reduceRight((rest, { from, text }) => rest.slice(0, from) + rest.slice(from + text.length), WHOLE);
    expect(left.split("\n").filter((line) => line.trim() !== "" && !line.startsWith("## "))).toEqual([]);
  });

  it("have a name in one line", () => {
    expect(nameOf("- **One** thing\n  - and more")).toBe("One thing");
    expect(nameOf("> [!NOTE]\n> Three `pages` were off.")).toBe("Three pages were off.");
    expect(nameOf("| Paper | Each |\n| --- | --- |")).toBe("Paper, Each");
    expect(nameOf("```sh\nmake\n```")).toBe("Code");
  });
});

describe("a remark", () => {
  it("starts with a tap on a piece, and a second one lets go", async () => {
    await enter();
    tap(screen.getByText("one column"));
    expect(marking()).toBe(true);
    // Nothing is written yet, and the keyboard stays away.
    expect(document.activeElement).not.toBe(remark());
    expect(remark().value).toBe("");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Add remark" }).disabled).toBe(true);
    tap(screen.getByText("one column"));
    expect(marking()).toBe(false);
    tap(screen.getByText("one column"));
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(marking()).toBe(false);
    expect(field().value).toBe("");
  });

  it("does not start with anything a browser does already", async () => {
    await enter();
    const words = screen.getByText("one column");
    tap(words, { moved: 30 });
    tap(words, { held: 900 });
    tap(screen.getByRole("link", { name: "The plan" }));
    tap(document.querySelector("pre")!);
    expect(marking()).toBe(false);
    getSelection()!.selectAllChildren(words);
    tap(words);
    expect(marking()).toBe(false);
    getSelection()!.removeAllRanges();
    // With the keyboard up a tap beside it closes that.
    act(() => field().focus());
    tap(words, { pointerType: "touch" });
    expect(marking()).toBe(false);
    tap(words);
    expect(marking()).toBe(true);
  });

  it("goes with the others in one message, each with its piece, and your own words after them", async () => {
    await enter();
    tap(screen.getByText("The date picker is the old one"));
    say("Use the new one");
    tap(screen.getByText("The page works on a phone now."));
    say("On which one?");
    tap(screen.getByText("Nothing is merged yet."));
    say("Merge it  ");
    expect(screen.getAllByRole("group", { name: "Your remark" }).map((one) => one.querySelector("p")!.textContent)).toEqual([
      "On which one?", "Use the new one", "Merge it  ",
    ]);
    fireEvent.change(field(), { target: { value: "And thanks" } });
    press("Send 3 remarks");
    await waitFor(() =>
      expect(told).toEqual([{
        id: ID,
        text: "And thanks",
        remarks: {
          answer: answerId(),
          items: [
            { piece: "The page works on a phone now.", text: "On which one?" },
            { piece: "- The date picker is the old one\n  - it still needs a label", text: "Use the new one" },
            { piece: "> [!NOTE]\n> Nothing is merged yet.", text: "Merge it" },
          ],
        },
      }]));
    await screen.findByRole("heading", { name: "Home" });
    await open();
    // Gone from the answer, and in what was sent from here.
    expect(screen.queryAllByRole("group", { name: "Your remark" })).toEqual([]);
    const sent = within(screen.getByRole("region", { name: "Sent from here" }));
    expect(sent.getAllByRole("listitem").map((one) => one.textContent)).toEqual([
      "The page works on a phone now.On which one?", "The date picker is the old oneUse the new one", "Nothing is merged yet.Merge it",
    ]);
  });

  it("stays when you let go, leave, or load the page again", async () => {
    const { unmount } = await enter();
    tap(screen.getByText("one column"));
    fireEvent.change(remark(), { target: { value: "Two on a" } });
    fireEvent.keyDown(remark(), { key: "Escape" });
    expect(screen.getByText("Two on a")).toBeTruthy();
    unmount();
    await enter();
    press("Change your remark on: The weeks are one column");
    expect(remark().value).toBe("Two on a");
    expect(document.activeElement).toBe(remark());
    say("Two on a tablet");
    expect(screen.getByRole("button", { name: "Send 1 remark" })).toBeTruthy();
    // Without a word there is none.
    press("Change your remark on: The weeks are one column");
    fireEvent.change(remark(), { target: { value: " " } });
    press("Close this remark");
    expect(screen.queryByRole("group", { name: "Your remarks" })).toBeNull();
  });

  it("is made with buttons as well", async () => {
    await enter();
    expect(screen.queryByRole("button", { name: /^Remark on: / })).toBeNull();
    press("Reply to a part");
    expect(screen.getAllByRole("button", { name: /^Remark on: / }).map((one) => one.getAttribute("aria-label"))).toEqual([
      "Remark on: The page works on a phone now.", "Remark on: The weeks are one column", "Remark on: The date picker is the old one",
      "Remark on: The plan has the rest", "Remark on: Nothing is merged yet.", "Remark on: Code",
    ]);
    press("Remark on: Code");
    expect(document.activeElement).toBe(remark());
    fireEvent.keyDown(remark(), { key: "Escape" });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Remark on: Code" }));
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.queryByRole("button", { name: /^Remark on: / })).toBeNull();
  });

  it("is on one answer at a time, and stays when a newer one comes", async () => {
    await enter();
    tap(screen.getByText("one column"));
    say("Two on a tablet");
    another = true;
    await news();
    await screen.findByText("It is merged.");
    expect(screen.getByText("They are about an earlier answer than the last one.")).toBeTruthy();
    tap(screen.getByText("It is merged."));
    expect(marking()).toBe(false);
    expect(screen.getByText("You have 1 remark on another answer. Send or remove them first.")).toBeTruthy();
    press("Remove 1 remark");
    press("Keep");
    press("Remove 1 remark");
    press("Remove 1 remark");
    tap(screen.getByText("It is merged."));
    say("Good");
    press("Send 1 remark");
    await waitFor(() => expect(told).toHaveLength(1));
    expect(told[0]!.remarks).toMatchObject({ items: [{ piece: "It is merged.", text: "Good" }] });
  });

  it("can be left out of a message that did not go", async () => {
    refuse = { status: 409, code: "stale", message: "A part does not stand there any more." };
    await enter();
    tap(screen.getByText("one column"));
    say("Two on a tablet");
    tap(screen.getByText("Nothing is merged yet."));
    say("Merge it");
    press("Send 2 remarks");
    await waitFor(() => expect(told).toHaveLength(1));
    await open();
    await screen.findByText("A part does not stand there any more.");
    press("Leave out the remark on: The weeks are one column");
    refuse = null;
    press("Try again");
    await waitFor(() => expect(told).toHaveLength(2));
    expect(told[1]!.id).toBe(told[0]!.id);
    expect(told[1]!.remarks).toMatchObject({ items: [{ text: "Merge it" }] });
  });

  it("can be spoken", async () => {
    vi.stubGlobal("indexedDB", fakeIndexedDB());
    const mic = fakeMicrophone();
    await enter();
    tap(screen.getByText("one column"));
    press("Record a voice clip");
    await screen.findByRole("button", { name: "Stop recording" });
    mic.wait(4);
    await act(async () => press("Add remark"));
    await waitFor(() => expect(marking()).toBe(false));
    expect(screen.getByRole("group", { name: "Your remark" }).textContent).toContain("4s");
    press("Send 1 remark");
    await waitFor(() => expect(told).toHaveLength(1));
    expect(told[0]).toMatchObject({ sounds: 1, remarks: { items: [{ piece: "- The weeks are **one column**", clip: 0 }] } });
  });

  it("is one of twenty at most", async () => {
    const lines = Array.from({ length: 21 }, (_, at) => `- Point ${at + 1}`).join("\n");
    page = { events: [{ ...talk().events.at(-1)!, body: `one column\n\n${lines}` }] };
    await enter();
    for (let at = 1; at <= 20; at++) {
      tap(screen.getByText(`Point ${at}`));
      say(`${at}`);
    }
    tap(screen.getByText("Point 21"));
    expect(screen.getByText("20 remarks is the most in one message. Send those first.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add remark" })).toBeNull();
  });

  it("leaves no room for a suggested reply", async () => {
    page = { suggested: { id: "s1", text: "Go ahead" } };
    await enter();
    const offer = () => screen.queryByRole("button", { name: /^Suggested reply/ });
    expect(offer()).toBeTruthy();
    tap(screen.getByText("one column"));
    say("Two on a tablet");
    expect(offer()).toBeNull();
  });

  it("needs an answer as the session wrote it", async () => {
    const r = recorder(TALK.id, 1);
    r.add(28, "result", ANSWER, { status: "completed", buttons: [] }, { actor: "peer", msg: 903, run: "q-1" });
    page = { events: r.events };
    await enter();
    tap(screen.getByText("one column"));
    expect(marking()).toBe(false);
    expect(screen.queryByRole("button", { name: "Reply to a part" })).toBeNull();
  });

  it("shows with its piece in the conversation", async () => {
    const r = recorder(TALK.id, 1);
    r.add(20, "inbound", "Use the new one\n\nAnd thanks", {
      remarks: { answer: 1, text: "And thanks", items: [{ piece: "- The date **picker** is old", text: "Use the new one" }] },
    }, { actor: "owner", source: "user_message", msg: 905 });
    r.add(10, "result", ANSWER, { status: "completed", buttons: [] }, { msg: 907, run: "q-1" });
    page = { events: r.events };
    await enter();
    const list = screen.getByRole("list", { name: "Remarks" });
    expect(list.textContent).toBe("The date picker is oldUse the new one");
    expect(list.parentElement!.textContent).toContain("And thanks");
  });

  it("goes along with either button while the session is busy", async () => {
    page = { interrupt: { allowed: true, why: null, lost: [] } };
    await enter();
    tap(screen.getByText("one column"));
    say("Two on a tablet");
    expect(screen.queryByRole("button", { name: "Send 1 remark" })).toBeNull();
    press("Interrupt now");
    await waitFor(() => expect(told).toMatchObject([{ text: "", interrupt: true, remarks: { items: [{ text: "Two on a tablet" }] } }]));
  });
});
