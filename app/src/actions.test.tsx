import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ActionRequest, ActiveSessions, CloseResponse, ItemActionRequest, MoreAction, ProjectDeploy, RepoResponse, RestingItem, ThreadActions, ThreadResponse, ToClose, WaitingItem,
} from "../contract";
import { fakeId, NO_ACTIONS, NOW, recorder } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { busyHome, summaries } from "../fixtures/home";
import { settings } from "../fixtures/settings";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { ITEM, SESSION } from "./lib/doing";
import { createDevice, LoginContext } from "./lib/login";
import { Refused, UNKNOWN } from "./lib/refused";
import { homeHref, repoHref, threadHref } from "./lib/router";

/** Every button that has the bot do something: when it is there, what it asks first, and what it sends. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const TALK = summaries.find((t) => t.id === fakeId(399))!;
const NEW = fakeId(398);
const ANSWER = fakeId(903);
const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;

type Told = { path: string } & Partial<Omit<ActionRequest, "action"> & Omit<ItemActionRequest, "action"> & { action: string; threads: ToClose[] }>;
let told: Told[];
let home: ActiveSessions;
let page: Partial<ThreadResponse>;
let project: () => Promise<RepoResponse>;
let answer: (path: string) => unknown;
/** Nobody answers, not even with an error. */
let gone: boolean;

function talk(): ThreadResponse {
  const r = recorder(TALK.id, 1);
  r.add(30, "inbound", "First question", {}, { actor: "owner", source: "user_message", msg: 901 });
  r.add(28, "result", "First answer.", { status: "completed", buttons: [] }, { msg: 903, run: "q-1" });
  return {
    thread: TALK, events: r.events, next_after: r.events.at(-1)!.id, has_more: false, has_earlier: false,
    latest_id: r.events.at(-1)!.id, log_started_at: null, live: null, resting: null,
    actions: NO_ACTIONS, item: null, family: null, waiting: [], interrupt: null, live_page: false, voice: true, files: [],
    settings: settings(), ...page,
  };
}

const sent = () => ({ state: "sent", at: NOW, question: null, thread_id: TALK.id });
const closed = (more: Partial<CloseResponse> = {}): CloseResponse => ({ closed: [TALK.id], stayed: [], undo_until: NOW + 60, ...more });
const stale = (message: string) => () => {
  throw new Refused(409, "stale", message, null);
};

beforeEach(() => {
  localStorage.clear();
  told = [];
  home = { ...busyHome, families: [], waiting: [], resting: [], running: [], snoozed: [], outcomes: [] };
  page = {};
  answer = sent;
  gone = false;
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    if (gone) throw new TypeError("Failed to fetch");
    const path = url.href.split("/api/v1/")[1]!;
    const reply = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init.method === "POST") {
      told.push({ path, ...(JSON.parse(String(init.body)) as ActionRequest) });
      try {
        return reply(answer(path));
      } catch (e) {
        if (!(e instanceof Refused)) throw e;
        return reply({ error: { code: e.code, message: e.said } }, e.status);
      }
    }
    if (path === "home") return reply(home);
    if (path === "repos/kettle") return reply(await project());
    if (path.startsWith(`threads/${TALK.id}?`)) return reply(talk());
    if (path.startsWith(`threads/${NEW}?`)) return reply({ ...talk(), thread: { ...TALK, id: NEW, title: "Branched off" } });
    return reply({ error: { code: "not_found", message: "There is no such thing." } }, 404);
  });
});
afterEach(() => vi.unstubAllGlobals());

const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const noButton = (name: string | RegExp) => expect(screen.queryByRole("button", { name })).toBeNull();
const tap = (name: string | RegExp) => fireEvent.click(button(name));
const news = () => act(async () => void window.dispatchEvent(new Event("online")));
const says = (text: string | RegExp) => screen.findByText(text);

async function start(hash = homeHref()) {
  history.replaceState(null, "", hash);
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  const { data, login } = createClient(createDevice());
  const { container } = render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  return container;
}
/** The session, from home: that is where leaving it leads. */
async function enter() {
  const container = await start();
  act(() => void (window.location.hash = threadHref(TALK.id)));
  await screen.findByText("First answer.");
  return container;
}
const can = (offered: ThreadActions["can"], more: Partial<ThreadActions> = {}): ThreadActions => ({ ...NO_ACTIONS, can: offered, ...more });
const isAt = (hash: string) => waitFor(() => expect(window.location.hash).toBe(hash));
const card = (name: string) => screen.getByRole("region", { name });
const path = `threads/${TALK.id}/action`;

const wake: RestingItem = {
  id: "w-1", thread_id: TALK.id, repo: TALK.repo, title: TALK.title, why: "wake", what: "the build should be done",
  since: NOW - 600, until: NOW + 1200, count: 0, can: ["start_now", "stop_waiting"],
};
const item = (kind: string, change: Partial<WaitingItem> = {}): WaitingItem => ({
  kind, key: `${kind}:1`, repo: "kettle", thread_id: null, title: "Something", detail: "", since: NOW - 300, back_at: null, target: null, hidden: false,
  actions: [], about: [], stamp: null, busy: false, opens: null, count: 1, ...change,
});

describe("what the bot has to say itself", () => {
  const key = "notice:schedule_failed:s1";
  const failed = item("notice_wrong", {
    key, title: "A schedule failed: Tides", detail: "It did not answer. See https://bot.example.ts.net/x and <b>that</b>.", repo: "kettle",
    actions: ["got_it"], stamp: "17.5:3", opens: { to: "thread", id: TALK.id }, count: 3,
  });

  it("stands in the open above the inbox, with where it belongs and how often", async () => {
    home.waiting = [
      { ...item("your_turn"), thread_id: TALK.id }, item("notice_news", { title: "The bot was away", actions: ["got_it"], stamp: "1" }), failed,
      item("notice_ask", { title: "A new device can open your app", actions: ["got_it"], stamp: "2", opens: { to: "devices", id: "" } }),
    ];
    const container = await start();
    const box = card("From the bot");
    expect(within(box).getAllByRole("heading", { level: 3 }).map((h) => h.textContent))
      .toEqual(["A new device can open your app", "A schedule failed: Tides", "The bot was away"]);
    expect(within(box).getByRole("link", { name: failed.title }).getAttribute("href")).toBe(threadHref(TALK.id));
    expect(within(box).getByRole("link", { name: "A new device can open your app" }).getAttribute("href")).toBe("#/devices");
    // It happened somewhere that has no page of its own.
    expect(within(box).queryByRole("link", { name: "The bot was away" })).toBeNull();
    expect(within(box).getByText(/^3 times/)).toBeTruthy();
    // Words from elsewhere are words: no link, no markup.
    expect(within(box).getByText(failed.detail)).toBeTruthy();
    expect(box.querySelector('a[href*="bot.example"], b')).toBeNull();
    // Only what asks is in amber.
    expect(container.querySelectorAll(".from-need-from")).toHaveLength(1);
    const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(headings.findIndex((h) => h!.startsWith("From the bot"))).toBeLessThan(headings.indexOf("Inbox"));
  });

  it("goes with one tap, as it was shown", async () => {
    home.waiting = [failed];
    await start();
    tap("Got it");
    await waitFor(() => expect(told).toEqual([{ path: "items/action", id: ID, key, action: "got_it", stamp: "17.5:3" }]));
    home = { ...home, waiting: [] };
    await news();
    await waitFor(() => expect(screen.queryByRole("region", { name: "From the bot" })).toBeNull());
  });

  it("runs a failed schedule again with one tap, and says that it does", async () => {
    const again = { ...failed, actions: ["run_again", "got_it"] as WaitingItem["actions"] };
    home.waiting = [again];
    await start();
    tap("Run again");
    await waitFor(() => expect(told).toEqual([{ path: "items/action", id: ID, key, action: "run_again", stamp: "17.5:3" }]));
    home = { ...home, waiting: [{ ...again, actions: [], busy: true }] };
    await news();
    await waitFor(() => expect(within(card("From the bot")).queryByRole("button", { name: "Got it" })).toBeNull());
    expect(within(card("From the bot")).getAllByRole("status").map((s) => s.textContent)).toContain("It runs again");
  });

  it("stays when it happened again meanwhile, and says why", async () => {
    home.waiting = [failed];
    answer = stale("That changed in the meantime. Nothing was done.");
    await start();
    tap("Got it");
    await says(/That changed in the meantime/);
    expect(button("Got it")).toBeTruthy();
  });

  it("opens nothing that this version does not know", async () => {
    home.waiting = [{ ...failed, opens: { to: "somewhere_new" as "repo", id: "x" } }];
    await start();
    expect(screen.queryByRole("link", { name: failed.title })).toBeNull();
    expect(screen.getByText(failed.title)).toBeTruthy();
  });
});

describe("what an answer offers", () => {
  it("has its plan built and shipped with one tap, and is left like after a message", async () => {
    page = { actions: can({ build_and_ship: "q-1", tldr: "q-1" }) };
    await enter();
    tap("Build & ship");
    await isAt(homeHref());
    expect(told).toEqual([{ path, id: ID, action: "build_and_ship", target: "q-1", message_id: null }]);
  });

  it("gets a short version below it, and you stay to read that", async () => {
    page = { actions: can({ tldr: "q-1" }) };
    await enter();
    tap("Short version");
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "tldr", target: "q-1", message_id: null }]));
    await news();
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("says where it stands, below the answer", async () => {
    page = { actions: can({ where: "q-1" }) };
    await enter();
    tap("Where are we?");
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "where", target: "q-1", message_id: null }]));
    await news();
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("starts fresh when there is little room, and you stay to read the summary", async () => {
    page = { actions: can({ fresh_start: "q-1" }), full: { next: "old", why_not: null } };
    await enter();
    expect(card("Room in this conversation").textContent).toContain("nearly full");
    tap("Start fresh with a summary");
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "fresh_start", target: "q-1", message_id: null }]));
    await news();
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("goes back to the old conversation until a message is sent", async () => {
    page = { actions: can({ fresh_back: "q-1" }), full: { next: "fresh", why_not: null } };
    await enter();
    expect(card("Room in this conversation").textContent).toContain("Your next message starts fresh");
    tap("Go on in the old one");
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "fresh_back", target: "q-1", message_id: null }]));
  });

  it("says why it can't start fresh now, and has no button for it", async () => {
    page = { actions: can({ fresh_start: "q-1" }), full: { next: "old", why_not: "Its work is not merged yet." } };
    await enter();
    expect(card("Room in this conversation").textContent).toContain("Not now: Its work is not merged yet.");
    noButton("Start fresh with a summary");
  });

  it("says nothing about room while there is some, or with a bot from before this", async () => {
    page = { actions: can({ where: "q-1" }), full: null };
    await enter();
    expect(screen.queryByRole("region", { name: "Room in this conversation" })).toBeNull();
  });

  it("shows neither on another answer than the one they are about", async () => {
    page = { actions: can({ build_and_ship: "q-2", tldr: "q-2", where: "q-2" }) };
    await enter();
    noButton("Build & ship");
    noButton("Short version");
    noButton("Where are we?");
  });

  it("goes past the check that stopped a chain", async () => {
    page = { actions: can({ continue_anyway: "q-1" }), item: item("chain_paused", { thread_id: TALK.id, detail: "The check could not be done" }) };
    await enter();
    expect(card("Going on").textContent).toContain("A check stopped the chain");
    tap("Continue anyway");
    await isAt(homeHref());
    expect(told).toEqual([{ path, id: ID, action: "continue_anyway", target: "q-1", message_id: null }]);
  });

  it("is noted as one that got past everything, then its kind, and then there is nothing to tap", async () => {
    page = { actions: can({}, { missed: { "q-1": null } }) };
    answer = () => {
      const kind = told.length === 1 ? null : "too_narrow";
      page = { actions: can({}, { missed: { "q-1": { id: "m-1", kind } } }) };
      return sent();
    };
    await enter();
    expect(screen.queryByText(/^Noted/)).toBeNull();
    tap("More about this answer");
    tap("This got past everything");
    await says("Noted: this got past everything");
    noButton("This got past everything");
    fireEvent.click(await screen.findByRole("button", { name: "Too narrow" }));
    await says("Noted: this got past everything (too narrow)");
    noButton("Too narrow");
    noButton("Bug");
    expect(told).toEqual([
      { path, id: ID, action: "missed", target: "q-1", message_id: null },
      { path, id: ID, action: "missed_narrow", target: "m-1", message_id: null },
    ]);
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("has nothing more to it with a bot that does not say so", async () => {
    await enter();
    noButton("More about this answer");
  });
});

describe("a session that waits by itself", () => {
  const waits = { resting: wake, actions: can({ start_now: "w-1", stop_waiting: "w-1" }) };

  it("goes on now with one tap, and is left like after a message", async () => {
    page = waits;
    await enter();
    expect(card("Waiting").textContent).toContain("the build should be done");
    tap("Start now");
    await isAt(homeHref());
    expect(told).toEqual([{ path, id: ID, action: "start_now", target: "w-1", message_id: null }]);
    await says(`${TALK.title} goes on now`);
  });

  it("stops waiting after a second tap that says what goes on", async () => {
    page = waits;
    await enter();
    tap("Stop waiting");
    const question = screen.getByRole("group", { name: /A job it waits for is not stopped/ });
    expect(document.activeElement).toBe(button("Cancel"));
    noButton("Start now");
    tap("Cancel");
    expect(question.isConnected).toBe(false);
    expect(document.activeElement).toBe(button("Stop waiting"));
    expect(told).toEqual([]);
    tap("Stop waiting");
    tap("Stop waiting");
    page = {};
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "stop_waiting", target: "w-1", message_id: null }]));
    await news();
    await waitFor(() => expect(screen.queryByRole("region", { name: "Waiting" })).toBeNull());
    // There is nothing to leave for.
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("says so when it had gone on already", async () => {
    page = waits;
    answer = stale("That is over already.");
    await enter();
    tap("Start now");
    await says("That is over already.");
    page = {};
    await news();
    await waitFor(() => noButton("Start now"));
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("has the same behind its row, and stays on the list", async () => {
    home = { ...home, resting: [wake] };
    await start();
    fireEvent.click(await screen.findByRole("button", { name: /waiting/i }));
    tap(`Options: ${TALK.title}`);
    const sheet = within(screen.getByRole("dialog"));
    fireEvent.click(sheet.getByRole("button", { name: "Start now" }));
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "start_now", target: "w-1", message_id: null }]));
    await says(`${TALK.title} goes on now`);
    expect(window.location.hash).toBe(homeHref());
  });

  it("can only be let go once it was asked to go on", async () => {
    page = { resting: { ...wake, can: ["stop_waiting"] }, actions: can({ stop_waiting: "w-1" }) };
    await enter();
    expect(button("Stop waiting")).toBeTruthy();
    noButton("Start now");
  });
});

describe("a start that is held", () => {
  const start_pick = item("start_pick", { key: "start:9", thread_id: TALK.id, title: TALK.title, detail: "Redraw it" });
  const all = can({ start_now: "9", queue: "9", stop_waiting: "9" });

  it("asks what to do at the usage limit", async () => {
    page = { item: start_pick, actions: all };
    await enter();
    const at = within(card("Waiting"));
    expect(at.getAllByRole("button").map((b) => b.textContent)).toEqual(["Run now", "After the limit", "Cancel it"]);
    tap("After the limit");
    await isAt(homeHref());
    expect(told).toEqual([{ path, id: ID, action: "queue", target: "9", message_id: null }]);
    await says(`${TALK.title} starts after the limit`);
  });

  it("does not start at all after a second tap", async () => {
    page = { resting: { ...wake, why: "brake", what: "Redraw it" }, actions: can({ start_now: "9", stop_waiting: "9" }) };
    await enter();
    expect(button("Run now")).toBeTruthy();
    tap("Cancel it");
    const asked = within(screen.getByRole("group", { name: /It will not start/ }));
    expect(asked.getAllByRole("button").map((b) => b.textContent)).toEqual(["Cancel it", "Keep it"]);
    tap("Cancel it");
    await waitFor(() => expect(told).toMatchObject([{ action: "stop_waiting", target: "9" }]));
  });
});

describe("a session that stands still", () => {
  const ways: [MoreAction, string, string, string][] = [
    ["retry", "failed_run", "Try again", "tries again"],
    ["continue", "chain_paused", "Continue", "goes on"],
    ["resume", "resume_parent", "Continue with the results", "goes on with the results"],
    ["resolve", "merge_failed", "Resolve with Claude", "resolves its merge"],
  ];
  it.each(ways)("goes on with %s", async (action, kind, label, done) => {
    page = { item: item(kind, { thread_id: TALK.id, detail: "What it stopped at" }), actions: can({ [action]: "q-7" }) };
    await enter();
    // What the bot says about the helpers names a button on a card in Discord.
    const said = card("Going on").textContent!.includes("What it stopped at");
    expect(said).toBe(action !== "resume");
    tap(label);
    await isAt(homeHref());
    expect(told).toEqual([{ path, id: ID, action, target: "q-7", message_id: null }]);
    await says(`${TALK.title} ${done}`);
  });

  it("asks one thing when a merge failed: the way out of it first, the same merge again below it", async () => {
    const branch = { instance_id: "t-9", name: "work/t-9", into: "master", busy: false };
    page = { item: item("merge_failed", { thread_id: TALK.id, detail: "work/t-9 did not merge" }), actions: { ...can({ resolve: "t-9" }), branch } };
    await enter();
    const [first, second] = [card("Going on"), card("Branch")];
    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(first.className).toContain("need");
    expect(second.className).not.toContain("need");
    expect(second.textContent).toContain("Or try the merge once more");
  });

  it("offers it too when nothing asks for it any more, and does not stand out", async () => {
    page = { actions: can({ retry: "q-7" }) };
    await enter();
    expect(card("Going on").className).not.toContain("need");
    expect(button("Try again")).toBeTruthy();
  });

  it("says why it did not count, and stays", async () => {
    page = { actions: can({ retry: "q-7" }) };
    answer = stale("That can't be done any more.");
    await enter();
    tap("Try again");
    await says("That can't be done any more.");
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });
});

describe("the menu of a session", () => {
  it("asks where it stands as well", async () => {
    page = { actions: can({ where: "q-1", close: "q-1" }) };
    await enter();
    tap("More");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Where are we?" }));
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "where", target: "q-1", message_id: null }]));
  });
});

describe("closing a session", () => {
  const menu = async () => {
    await enter();
    tap("More");
    return within(screen.getByRole("dialog"));
  };

  it("takes one tap when nothing is open", async () => {
    page = { actions: can({ close: "q-1" }) };
    answer = () => closed();
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    await isAt(homeHref());
    expect(told).toEqual([{ path: "sessions/close", id: ID, threads: [{ thread: TALK.id, target: "q-1" }] }]);
    await says(`${TALK.title} is closed`);
  });

  it("can be undone from where you went", async () => {
    page = { actions: can({ close: "q-1" }) };
    answer = (path) => (path.endsWith("/undo") ? { back: [TALK.id] } : closed());
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    await isAt(homeHref());
    await says(`${TALK.title} is closed`);
    tap("Undo");
    await says(`${TALK.title} is open again`);
    expect(told[1]).toEqual({ path: "sessions/close/undo", id: told[0]!.id });
    noButton("Undo");
  });

  it("says so when that is too late", async () => {
    page = { actions: can({ close: "q-1" }) };
    answer = (path) => (path.endsWith("/undo") ? stale("It is too late to undo that.")() : closed());
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    await says(`${TALK.title} is closed`);
    tap("Undo");
    await says("It is too late to undo that.");
  });

  it("offers no Undo once the time for it is over", async () => {
    page = { actions: can({ close: "q-1" }) };
    answer = () => closed({ undo_until: NOW + 0.05 });
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    await says(`${TALK.title} is closed`);
    await waitFor(() => noButton("Undo"));
    await says(`${TALK.title} is closed`);
  });

  it("stays, and says why, when it could not be closed", async () => {
    page = { actions: can({ close: "q-1" }) };
    answer = () => closed({ closed: [], stayed: [{ thread: TALK.id, title: TALK.title, why: "It is working" }], undo_until: null });
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    expect(await sheet.findByText("It is working. It is still open.")).toBeTruthy();
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("says what is still open first", async () => {
    const branch = { instance_id: "t-90", name: "work/t-90", into: "main", busy: false };
    answer = () => closed();
    page = { actions: can({ close: "q-1" }, { branch, open: ["Try it on a phone"] }) };
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    expect(sheet.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "The branch work/t-90 is not merged", "Try it on a phone",
    ]);
    expect(document.activeElement).toBe(sheet.getByRole("button", { name: "Cancel" }));
    expect(told).toEqual([]);
    fireEvent.click(sheet.getByRole("button", { name: "Close it" }));
    await waitFor(() => expect(told).toMatchObject([{ threads: [{ thread: TALK.id, target: "q-1", confirmed: true }] }]));
  });

  const helpers = (n: number) =>
    Array.from({ length: n }, (_, i) => ({ thread: `9000000000000008${i + 10}`, target: `q-${i + 10}`, title: `Helper ${i + 1}`, repo: "kettle" }));
  const toClose = ({ thread, target }: { thread: string; target: string }) => ({ thread, target });

  it("closes the finished ones it started along with it, with one Undo", async () => {
    const started = helpers(3);
    page = { actions: can({ close: "q-1" }, { started }) };
    const all = [TALK.id, ...started.map((s) => s.thread)];
    answer = (path) => (path.endsWith("/undo") ? { back: all } : closed({ closed: all }));
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    expect(told).toEqual([]);
    expect(sheet.getByRole<HTMLInputElement>("checkbox", { name: "And the 3 sessions it started that are finished" }).checked).toBe(true);
    expect(sheet.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Helper 1 kettle", "Helper 2 kettle", "Helper 3 kettle"]);
    fireEvent.click(sheet.getByRole("button", { name: "Close it" }));
    await isAt(homeHref());
    expect(told).toEqual([{ path: "sessions/close", id: ID, threads: [{ thread: TALK.id, target: "q-1" }, ...started.map(toClose)] }]);
    await says("4 sessions closed");
    tap("Undo");
    await says("4 sessions open again");
  });

  it("closes it alone when the others are left out", async () => {
    page = { actions: can({ close: "q-1" }, { started: helpers(1) }) };
    answer = () => closed();
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    fireEvent.click(sheet.getByRole("checkbox", { name: "And the session it started that is finished" }));
    fireEvent.click(sheet.getByRole("button", { name: "Close it" }));
    await isAt(homeHref());
    expect(told).toMatchObject([{ threads: [{ thread: TALK.id, target: "q-1" }] }]);
    await says(`${TALK.title} is closed`);
  });

  it("shows eight of them first", async () => {
    page = { actions: can({ close: "q-1" }, { started: helpers(11) }) };
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    expect(sheet.getAllByRole("listitem")).toHaveLength(8);
    fireEvent.click(sheet.getByRole("button", { name: "and 3 more" }));
    expect(sheet.getAllByRole("listitem")).toHaveLength(11);
  });

  it("stays on the page when only the others were closed", async () => {
    const started = helpers(1);
    page = { actions: can({ close: "q-1" }, { started }) };
    answer = () => closed({ closed: [started[0]!.thread], stayed: [{ thread: TALK.id, title: TALK.title, why: "It is working" }] });
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Close this session" }));
    fireEvent.click(sheet.getByRole("button", { name: "Close it" }));
    await says("1 session closed, 1 session stays open");
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("is not offered when it can't be done", async () => {
    const sheet = await menu();
    expect(sheet.queryByRole("button", { name: "Close this session" })).toBeNull();
  });
});

describe("a name", () => {
  const field = async () => {
    await enter();
    tap("More");
    const sheet = within(screen.getByRole("dialog"));
    fireEvent.click(sheet.getByRole("button", { name: "Rename" }));
    return sheet;
  };
  const type = (sheet: ReturnType<typeof within>, name: string) => {
    fireEvent.change(sheet.getByLabelText("Name"), { target: { value: name } });
    fireEvent.submit(sheet.getByLabelText("Name"));
  };

  it("starts from what it is called now, and is sent as one line", async () => {
    const sheet = await field();
    const input = sheet.getByLabelText("Name") as HTMLInputElement;
    expect(input.value).toBe(TALK.title);
    expect(document.activeElement).toBe(input);
    type(sheet, "  Tides   of 2027 ");
    await says("It is called Tides of 2027 now");
    expect(told).toEqual([{ path: `threads/${TALK.id}/name`, id: ID, name: "Tides of 2027" }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("does nothing without a name, or with the one it has", async () => {
    const sheet = await field();
    type(sheet, "   ");
    expect((sheet.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    type(sheet, TALK.title);
    expect(told).toEqual([]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does nothing with a longer one that you did not touch", async () => {
    page = { thread: { ...TALK, title: "Tide ".repeat(20).trim() } };
    const sheet = await field();
    expect((sheet.getByLabelText("Name") as HTMLInputElement).value).toHaveLength(80);
    fireEvent.submit(sheet.getByLabelText("Name"));
    expect(told).toEqual([]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("starts empty for one without a title", async () => {
    page = { thread: { ...TALK, title: "Untitled session" } };
    const sheet = await field();
    expect((sheet.getByLabelText("Name") as HTMLInputElement).value).toBe("");
  });

  it("says why it was refused and keeps what was typed", async () => {
    answer = () => {
      throw new Refused(400, "bad_request", "That looks like a key.", null);
    };
    const sheet = await field();
    type(sheet, "something");
    await waitFor(() => expect(sheet.getByRole("alert").textContent).toBe("That looks like a key."));
    expect((sheet.getByLabelText("Name") as HTMLInputElement).value).toBe("something");
  });

  it("is the options again the next time the menu opens", async () => {
    const sheet = await field();
    fireEvent.click(sheet.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    tap("More");
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "Rename" })).toBeTruthy();
  });
});

describe("a pin", () => {
  const menu = async () => {
    await enter();
    tap("More");
    return within(screen.getByRole("dialog"));
  };

  it("is set from the menu, and says so", async () => {
    const sheet = await menu();
    fireEvent.click(sheet.getByRole("button", { name: "Pin" }));
    await says(`${TALK.title} is pinned`);
    expect(told).toEqual([{ path: `threads/${TALK.id}/pin`, id: ID, pinned: true }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(window.location.hash).toBe(threadHref(TALK.id));
  });

  it("can be taken away again", async () => {
    page = { thread: { ...TALK, pinned: true, pinned_at: NOW } };
    const sheet = await menu();
    expect(sheet.queryByRole("button", { name: "Pin" })).toBeNull();
    fireEvent.click(sheet.getByRole("button", { name: "Unpin" }));
    await says(`${TALK.title} is not pinned any more`);
    expect(told).toEqual([{ path: `threads/${TALK.id}/pin`, id: ID, pinned: false }]);
  });

  it("is only a group on the page of a project, not on Home", async () => {
    const kept = { ...TALK, pinned: true, pinned_at: NOW };
    home = { ...home, pinned: [kept], families: [] } as ActiveSessions;
    await start();
    expect(screen.queryByText("Pinned")).toBeNull();
  });
});

describe("a new session from an answer", () => {
  const on = { actions: can({ branch: "q-1" }, { answers: { [ANSWER]: "q-1" } }) };

  it("opens the new one", async () => {
    page = on;
    answer = () => ({ ...sent(), thread_id: NEW });
    await enter();
    tap("New session from this answer");
    await isAt(threadHref(NEW));
    expect(told).toEqual([{ path, id: ID, action: "branch", target: "q-1", message_id: ANSWER }]);
    await screen.findByRole("heading", { level: 1, name: "Branched off" });
  });

  it("only says where it is when you went on meanwhile", async () => {
    page = on;
    let done: () => void = () => {};
    const wait = new Promise<void>((go) => (done = go));
    const plain = fetch;
    vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
      if (init.method === "POST") await wait;
      return plain(url, init);
    });
    answer = () => ({ ...sent(), thread_id: NEW });
    await enter();
    tap("New session from this answer");
    act(() => void (window.location.hash = homeHref()));
    await screen.findByText(/Nothing needs you/);
    await act(async () => done());
    const note = (await says(`A new session from ${TALK.title} is ready`)).closest("[role=status]")!.parentElement!;
    expect(within(note).getByRole("link").getAttribute("href")).toBe(threadHref(NEW));
    expect(window.location.hash).toBe(homeHref());
  });

  it("is on the menu for the whole session, and not on an answer that can't be picked up", async () => {
    page = { actions: can({ branch: "q-1" }) };
    await enter();
    noButton("New session from this answer");
    tap("More");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "New session from here" }));
    await waitFor(() => expect(told).toEqual([{ path, id: ID, action: "branch", target: "q-1", message_id: null }]));
  });
});

describe("a project that asks for a key", () => {
  const key = item("secret_request", {
    key: "secret:abc", thread_id: TALK.id, title: TALK.title, detail: "Asks for SMS_KEY", actions: ["allow", "deny"],
    about: [{ what: "key", lines: ["SMS_KEY"] }, { what: "project", lines: ["kettle"] }, { what: "reason", lines: ["To send a text"] }],
  });

  it("gets it after a second tap that names both", async () => {
    page = { item: key };
    await enter();
    expect(card("Request").textContent).toContain("To send a text");
    tap("Allow");
    expect(screen.getByRole("group", { name: /Let kettle use SMS_KEY\?/ })).toBeTruthy();
    expect(document.activeElement).toBe(button("Cancel"));
    tap("Allow the key");
    await waitFor(() => expect(told).toEqual([{ path: "items/action", id: ID, key: "secret:abc", action: "allow", stamp: null }]));
    await says("The project can use the key now");
  });

  it("does not get it with one tap", async () => {
    page = { item: key };
    await enter();
    tap("Deny");
    await waitFor(() => expect(told).toMatchObject([{ key: "secret:abc", action: "deny" }]));
  });
});

describe("a project's own deploy", () => {
  const ready = (more: Partial<WaitingItem> = {}): ProjectDeploy => ({
    bot: false, label: "Restart", last: null,
    item: item("deploy", {
      key: "deploy:kettle:", repo: "kettle", title: "Deploy", stamp: "5f1d", actions: ["deploy"],
      about: [{ what: "command", lines: ["./hub.sh"] }, { what: "folder", lines: ["~/hub"] }], ...more,
    }),
  });
  const visit = async (deploy: ProjectDeploy) => {
    project = async () => ({ ...(await fixtureData.repo("kettle"))!, deploy });
    await start(repoHref("kettle"));
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^${deploy.label}`) }));
  };

  it("runs after a second tap, that names who works there", async () => {
    await visit(ready({ about: [{ what: "command", lines: ["./hub.sh"] }, { what: "working", lines: ["Quieter lid"] }] }));
    expect((await says("./hub.sh")).tagName).toBe("CODE");
    const run = () => screen.getAllByRole("button", { name: "Restart" }).at(-1)!;
    fireEvent.click(run());
    expect(told).toEqual([]);
    expect(screen.getByRole("group", { name: /Restart now\?.*"Quieter lid" is working in this project/ })).toBeTruthy();
    fireEvent.click(run());
    await waitFor(() => expect(told).toEqual([{ path: "items/action", id: ID, key: "deploy:kettle:", action: "deploy", stamp: "5f1d" }]));
  });

  it("is approved first when it never was", async () => {
    await visit(ready({ actions: ["approve"] }));
    await says(/You have not approved this command yet/);
    tap("Approve the command");
    tap("Approve it");
    await waitFor(() => expect(told).toMatchObject([{ action: "approve", stamp: "5f1d" }]));
  });

  it("says how the last one went", async () => {
    await visit({ ...ready(), last: { ok: false, text: "exit 1", output: ["Copying", "No space"], at: NOW - 60 } });
    await says("The last deploy failed");
    tap("What it said");
    expect((await says(/No space/)).tagName).toBe("CODE");
  });

  it("has no button for the bot itself, nor a second one for a deploy that waits", async () => {
    await visit({ bot: true, label: "Restart", item: null, last: null });
    expect((await screen.findByRole("link", { name: "Settings" })).getAttribute("href")).toBe("#/settings");
    expect(screen.getAllByRole("button", { name: /^Restart/ })).toHaveLength(1);
    cleanup();
    await visit({ bot: false, label: "Deploy", item: null, last: null });
    await says(/It is at the top of this page/);
    expect(screen.getAllByRole("button", { name: /^Deploy/ })).toHaveLength(1);
  });
});

describe("what is not a session", () => {
  const command = { what: "command" as const, lines: ["./deploy.sh --site berths"] };
  const deploy = item("deploy", {
    key: "deploy:harbor:41c9", repo: "harbor", title: "Berth calendar", stamp: "5f1d", actions: ["approve"],
    about: [command, { what: "changes", lines: ["Berth calendar", "Shorter names"] }],
  });
  /** One of them opens by itself, more of them do not. */
  const show = async (...items: WaitingItem[]) => {
    home = { ...home, waiting: items };
    await start();
    fireEvent.click(await screen.findByRole("button", { name: /^1 (deploy|bot update|question from)/ }));
  };

  it("shows the command before it is approved, and approving runs nothing", async () => {
    await show(deploy);
    expect((await says(command.lines[0]!)).tagName).toBe("CODE");
    noButton("Deploy");
    tap("Approve the command");
    expect(screen.getByRole("group", { name: /Nothing runs yet/ })).toBeTruthy();
    // It is still there to be read.
    expect(screen.getByText(command.lines[0]!)).toBeTruthy();
    tap("Approve it");
    await waitFor(() => expect(told).toEqual([{ path: "items/action", id: ID, key: deploy.key, action: "approve", stamp: "5f1d" }]));
    home = { ...home, waiting: [{ ...deploy, actions: ["deploy"] }] };
    await news();
    await waitFor(() => button("Deploy"));
    tap("Deploy");
    expect(told).toHaveLength(1);
    tap("Deploy");
    await waitFor(() => expect(told).toHaveLength(2));
    expect(told[1]).toMatchObject({ action: "deploy", stamp: "5f1d" });
  });

  it("asks again about another command", async () => {
    await show({ ...deploy, actions: ["deploy"] });
    await waitFor(() => button("Deploy"));
    tap("Deploy");
    expect(screen.getByRole("group", { name: /Deploy now/ })).toBeTruthy();
    home = { ...home, waiting: [{ ...deploy, actions: ["approve"], stamp: "77aa", about: [{ what: "command", lines: ["rm -r site"] }] }] };
    await news();
    await says("rm -r site");
    expect(screen.queryByRole("group", { name: /Deploy now/ })).toBeNull();
    noButton("Deploy");
    expect(told).toEqual([]);
  });

  it("says what is going on, whoever asked for it", async () => {
    await show({ ...deploy, actions: [], busy: true });
    await waitFor(() => expect(screen.getAllByText(ITEM.deploy.going).length).toBeGreaterThan(0));
    noButton("Deploy");
  });

  it("says that the bot restarts, and not that something is wrong", async () => {
    const update = item("update_ready", {
      key: "update:9f", repo: null, title: "2 new commits", actions: ["apply", "later"], about: [{ what: "commits", lines: ["Quieter notices"] }],
    });
    await show(update);
    await waitFor(() => button("Update the bot"));
    tap("Update the bot");
    expect(screen.getByRole("group", { name: /What works now finishes first/ })).toBeTruthy();
    tap("Update the bot");
    await waitFor(() => expect(told).toMatchObject([{ key: "update:9f", action: "apply", stamp: null }]));
    gone = true;
    await news();
    await says("The bot is restarting. This comes back by itself.");
    gone = false;
    home = { ...home, waiting: [] };
    await news();
    await waitFor(() => expect(screen.queryByText("The bot is restarting. This comes back by itself.")).toBeNull());
  });

  it("puts an update off with one tap", async () => {
    await show(item("update_ready", { key: "update:9f", repo: null, title: "2 new commits", actions: ["apply", "later"] }));
    await waitFor(() => button("Later"));
    tap("Later");
    await waitFor(() => expect(told).toMatchObject([{ key: "update:9f", action: "later" }]));
    await says("The update comes back tomorrow");
  });

  it("answers another machine after a second tap, below its question", async () => {
    await show(item("peer_run_once", {
      key: "peer:12", title: "Question from the other machine", actions: ["run", "decline"],
      about: [{ what: "question", lines: ["Which tiles are cached?"] }],
    }));
    await says("Which tiles are cached?");
    tap("Run once");
    expect(screen.getByRole("group", { name: /can only read/ })).toBeTruthy();
    tap("Run it once");
    await waitFor(() => expect(told).toMatchObject([{ key: "peer:12", action: "run" }]));
  });

  it("can be tapped again when nobody answered, as the same tap", async () => {
    await show({ ...deploy, actions: ["deploy"] });
    await waitFor(() => button("Deploy"));
    answer = () => {
      throw new TypeError("Failed to fetch");
    };
    const twice = async () => {
      tap("Deploy");
      tap("Deploy");
      await waitFor(() => button("Deploy"));
    };
    await twice();
    await says(UNKNOWN);
    await twice();
    await waitFor(() => expect(told).toHaveLength(2));
    expect(told[1]).toEqual(told[0]);
  });

  it("says what came of it, all of it", async () => {
    const text = "Error: the shop did not answer within 30 seconds, and then the old one was put back";
    home = { ...home, outcomes: [{ key: "deploy:harbor:41c9", repo: "harbor", title: "harbor", text, ok: false, at: NOW - 60 }] };
    await start();
    expect((await says(text)).className).not.toContain("truncate");
  });
});

describe("the words", () => {
  const all = [...Object.entries(SESSION), ...Object.entries(ITEM)];
  it("ask once more before anything that can't be taken back or reaches outside", () => {
    const asks = all.filter(([, words]) => words.confirm).map(([action]) => action);
    expect(asks).toEqual(["discard", "stop", "stop_waiting", "allow", "approve", "deploy", "apply", "run"]);
  });
  it("name nothing of another app", () => {
    expect(JSON.stringify(all)).not.toMatch(/discord/i);
  });
});

afterEach(cleanup);
