import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ThreadResponse } from "../contract";
import { fakeId, NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { busyHome, summaries } from "../fixtures/home";
import { RESULTS_REPO } from "../fixtures/live";
import { App } from "./app";
import { createClient, UPLOAD_TIMEOUT } from "./lib/client";
import { MAX_CLIPS } from "./lib/clips";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { GOES, lostClip } from "./lib/outbox";
import { askHref, homeHref, newHref, threadHref } from "./lib/router";
import { fakeIndexedDB, fakeMicrophone } from "./test-voice";

/** Voice clips, from the microphone up to what is sent to the bot. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();
let hidden = false;
Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });

const TALK = summaries.find((t) => t.id === fakeId(399))!;
const ROW = { card: "stations", row: "station-1" };
type Answer = { status?: number; body: unknown };
const sent: Answer = { body: { state: "sent", at: NOW } };
const refuse = (status: number, code: string, message: string): Answer => ({ status, body: { error: { code, message } } });
const down = () => Promise.reject(new TypeError("Failed to fetch"));

interface Upload {
  /** The part of its address before the id. */
  to: string;
  id: string;
  /** Every part of the form, in order. */
  parts: [string, string, string][];
}
let uploads: Upload[];
let texts: unknown[];
let reply: (upload: Upload) => Answer | Promise<Answer>;
let fate: Answer | null;
let hears: boolean;
let mic: ReturnType<typeof fakeMicrophone>;
let kept: ReturnType<typeof fakeIndexedDB>["kept"];
let play: ReturnType<typeof vi.fn>;

beforeEach(() => {
  history.replaceState(null, "", "#/");
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  hidden = false;
  uploads = [];
  texts = [];
  reply = () => sent;
  fate = null;
  hears = true;
  mic = fakeMicrophone();
  const database = fakeIndexedDB();
  kept = database.kept;
  vi.stubGlobal("indexedDB", database.indexedDB);
  URL.createObjectURL = () => "blob:a-clip";
  URL.revokeObjectURL = () => {};
  play = vi.fn(async function (this: HTMLAudioElement) {
    fireEvent.play(this);
  });
  HTMLMediaElement.prototype.play = play as typeof HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.pause = function () {
    fireEvent.pause(this);
  };
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    const { status = 200, body } = await answer(path, init);
    return new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function answer(path: string, init: RequestInit): Promise<Answer> {
  const nothing = refuse(404, "not_found", "The bot has nothing with this id.");
  if (path.startsWith("sends/")) return fate ?? nothing;
  const [, to, id] = /^(threads\/\d+|repos\/[^/]+\/sessions)\/(?:voice\/)?([0-9a-f]{32})(?:\/voice)?$/.exec(path) ?? [];
  if (to && id) {
    expect(path).toBe(to.startsWith("threads") ? `${to}/voice/${id}` : `${to}/${id}/voice`);
    // The browser names the form itself, with what separates its parts.
    expect(init.headers).not.toHaveProperty("Content-Type");
    const parts = await Promise.all(
      [...(init.body as FormData)].map(async ([name, value]): Promise<[string, string, string]> => {
        const file = value as File;
        return [name, file.type, new TextDecoder().decode(await file.arrayBuffer())];
      }),
    );
    const upload = { to, id, parts };
    uploads.push(upload);
    return await Promise.race([
      reply(upload),
      new Promise<never>((_, reject) => init.signal?.addEventListener("abort", () => reject(new Error("aborted")))),
    ]);
  }
  if (init.method === "POST") {
    texts.push(JSON.parse(String(init.body)));
    return sent;
  }
  if (path === "home") return { body: busyHome };
  if (path === `repos/${RESULTS_REPO}`) return { body: { ...(await fixtureData.repo(RESULTS_REPO)), voice: hears } };
  if (path === `repos/${RESULTS_REPO}/live/${ROW.card}/${ROW.row}`) return { body: await fixtureData.liveRow(RESULTS_REPO, ROW) };
  if (path.startsWith(`threads/${TALK.id}?`)) {
    const thread = (await fixtureData.thread(TALK.id, { limit: 300 })) as ThreadResponse;
    return { body: { ...thread, voice: hears } };
  }
  return nothing;
}

const goTo = (href: string) => act(() => void (window.location.hash = href));
const field = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
async function open() {
  goTo(threadHref(TALK.id));
  await field();
}
/** Again after the page was closed: only what the browser keeps is still there. */
async function enter() {
  cleanup();
  goTo(homeHref());
  const { data, login } = createClient(createDevice());
  render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await screen.findByRole("heading", { level: 2, name: "Inbox" });
  await open();
}
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const press = (name: string | RegExp) => fireEvent.click(button(name));
const start = async () => {
  press("Record a voice clip");
  await screen.findByRole("button", { name: "Stop recording" });
};
const stopped = () => screen.findByRole("button", { name: "Record a voice clip" });
async function clip(says: string, seconds = 12) {
  mic.says = says;
  await start();
  mic.wait(seconds);
  press("Stop recording");
  await stopped();
}
const write = async (text: string) => fireEvent.change(await field(), { target: { value: text } });
const chips = () => {
  const list = screen.queryByRole("list", { name: "Voice clips to send" });
  return list ? within(list).getAllByRole("listitem").map((chip) => chip.textContent) : [];
};
const home = () => screen.findByRole("heading", { level: 2, name: "Inbox" });
const said = () => screen.getAllByRole("status").map((status) => status.textContent).join("\n");
const WEBM = "audio/webm;codecs=opus";

describe("voice clips", () => {
  it("go out together with what you typed, complete and in order", async () => {
    await enter();
    await clip("first");
    await write("Look at\nthis: ");
    await clip("second", 75);
    expect(chips()).toEqual(["12s", "1m 15s"]);
    expect(uploads).toEqual([]);
    press("Send");
    await home();
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(uploads[0]!.parts).toEqual([
      ["text", "text/plain", "Look at\nthis:"],
      ["clip", WEBM, "first"],
      ["clip", WEBM, "second"],
    ]);
    expect(said()).toContain(`Sent to ${TALK.title}`);
    // Nothing of it is left behind once the bot has it.
    await waitFor(() => expect(kept.size).toBe(0));
    await open();
    expect(chips()).toEqual([]);
    expect((await field()).value).toBe("");
  });

  it("are enough without a text, and a text without them goes the usual way", async () => {
    await enter();
    expect(button("Send").disabled).toBe(true);
    await clip("only this");
    press("Send");
    await home();
    await waitFor(() => expect(uploads.map((u) => u.parts)).toEqual([[["clip", WEBM, "only this"]]]));
    await open();
    await write("No voice");
    press("Send");
    await waitFor(() => expect(texts).toMatchObject([{ text: "No voice" }]));
    expect(uploads).toHaveLength(1);
  });

  it("are still there after you left, and after the page was closed", async () => {
    await enter();
    await clip("one");
    await clip("two", 20);
    goTo(homeHref());
    await home();
    await open();
    expect(chips()).toEqual(["12s", "20s"]);
    await enter();
    expect(chips()).toEqual(["12s", "20s"]);
    press("Remove clip 1");
    expect(chips()).toEqual(["20s"]);
    await waitFor(() => expect(kept.size).toBe(1));
    press("Send");
    await waitFor(() => expect(uploads.map((u) => u.parts)).toEqual([[["clip", WEBM, "two"]]]));
  });

  it("are kept in the page by a browser that stores nothing, which says so", async () => {
    vi.stubGlobal("indexedDB", { open: () => { throw new Error("Not here"); } });
    await enter();
    await clip("one");
    await screen.findByText(/It is lost when you close this page/);
    goTo(homeHref());
    await home();
    await open();
    press("Send");
    await waitFor(() => expect(uploads.map((u) => u.parts)).toEqual([[["clip", WEBM, "one"]]]));
  });

  it("play one at a time, before you send them", async () => {
    await enter();
    await clip("one");
    await clip("two");
    await waitFor(() => expect(button(/^Play clip 2/).disabled).toBe(false));
    press("Play clip 1, 12s");
    await screen.findByRole("button", { name: "Pause clip 1, 12s" });
    press("Play clip 2, 12s");
    await screen.findByRole("button", { name: "Pause clip 2, 12s" });
    expect(button("Play clip 1, 12s")).toBeTruthy();
    expect(play).toHaveBeenCalledTimes(2);
    // Otherwise it is in the next clip.
    await start();
    expect(button("Play clip 2, 12s")).toBeTruthy();
  });

  it("only open the microphone and hold the screen while recording", async () => {
    await enter();
    expect(mic.ask).not.toHaveBeenCalled();
    await start();
    expect(mic.tracks[0]!.stop).not.toHaveBeenCalled();
    mic.wait(3);
    press("Stop recording");
    await stopped();
    expect(mic.tracks[0]!.stop).toHaveBeenCalled();
    await waitFor(() => expect(mic.released).toHaveBeenCalledTimes(1));
    await start();
    mic.wait(3);
    press("Discard");
    await stopped();
    expect(mic.tracks[1]!.stop).toHaveBeenCalled();
    expect(chips()).toEqual(["3s"]);
    // A slip of the finger is no clip.
    await start();
    press("Stop recording");
    await stopped();
    expect(chips()).toEqual(["3s"]);
    expect(said()).toContain("too short");
  });

  it("keep what you said so far when something ends the recording", async () => {
    await enter();
    const ends: (() => void)[] = [
      () => {
        hidden = true;
        document.dispatchEvent(new Event("visibilitychange"));
        hidden = false;
      },
      () => mic.tracks.at(-1)!.onended!(),
      // A call.
      () => mic.tracks.at(-1)!.onmute!(),
    ];
    for (const [at, end] of ends.entries()) {
      await start();
      mic.wait(8);
      act(end);
      await stopped();
      expect(chips()).toHaveLength(at + 1);
      expect(said()).toContain("What you said until then is kept.");
    }
    // Going to another page of the app does it too, and then you find it when you are back.
    await start();
    mic.wait(30);
    goTo(homeHref());
    await home();
    await open();
    await waitFor(() => expect(chips()).toEqual(["8s", "8s", "8s", "30s"]));
  });

  it("stop at ten of them, and say so", async () => {
    await enter();
    for (let nr = 0; nr < MAX_CLIPS; nr++) await clip(`clip ${nr}`, 2);
    press("Record a voice clip");
    await screen.findByText(/as much as one message can hold/);
    expect(mic.ask).toHaveBeenCalledTimes(MAX_CLIPS);
    press("Send");
    await waitFor(() => expect(uploads[0]?.parts.map((part) => part[2])).toEqual(Array.from({ length: MAX_CLIPS }, (_, nr) => `clip ${nr}`)));
  });

  it("take along what you are saying when you tap Send", async () => {
    await enter();
    mic.says = "still talking";
    await start();
    mic.wait(5);
    press("Send");
    await home();
    await waitFor(() => expect(uploads.map((u) => u.parts)).toEqual([[["clip", WEBM, "still talking"]]]));
  });

  it("go out once when Send is tapped twice while you are talking", async () => {
    await enter();
    fireEvent.change(await field(), { target: { value: "And this" } });
    mic.says = "still talking";
    await start();
    mic.wait(5);
    press("Send");
    press("Send");
    await home();
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(uploads[0]?.parts.map((part) => part[2])).toEqual(["And this", "still talking"]);
    expect(texts).toEqual([]);
  });
});

describe("the microphone button", () => {
  it.each([
    ["on a plain http page", () => vi.stubGlobal("isSecureContext", false), /needs the https address.*under Devices and apps/],
    ["in a browser without a recorder", () => vi.stubGlobal("MediaRecorder", undefined), /This browser can't record/],
    ["when the bot has no key", () => void (hears = false), /needs an OpenAI key/],
  ])("explains itself %s", async (_, set, why) => {
    set();
    await enter();
    press("Record a voice clip");
    await screen.findByText(why);
    expect(mic.ask).not.toHaveBeenCalled();
    press("Record a voice clip");
    expect(screen.queryByText(why)).toBeNull();
    // Text goes on as always.
    await write("Then typed");
    press("Send");
    await waitFor(() => expect(texts).toMatchObject([{ text: "Then typed" }]));
  });

  it.each([
    ["NotAllowedError", /microphone is blocked/],
    ["NotFoundError", /has no microphone/],
    ["NotReadableError", /else is using the microphone/],
    ["AbortError", /did not start/],
  ])("says what to do after %s, and works after that", async (name, why) => {
    await enter();
    mic.ask.mockRejectedValueOnce(new DOMException("No", name));
    press("Record a voice clip");
    await screen.findByText(why);
    await clip("now it does");
    expect(chips()).toEqual(["12s"]);
    expect(screen.queryByText(why)).toBeNull();
  });

  it("lets go of a microphone that came after you left", async () => {
    await enter();
    let allow = () => {};
    const asked = mic.ask.getMockImplementation()!;
    mic.ask.mockImplementationOnce(() => new Promise((done) => (allow = () => void asked().then(done))));
    press("Record a voice clip");
    goTo(homeHref());
    await home();
    await act(async () => allow());
    await waitFor(() => expect(mic.tracks[0]?.stop).toHaveBeenCalled());
    await open();
    expect(chips()).toEqual([]);
  });

  it.each([
    ["records", true],
    ["says that the bot has no key to write it out with", false],
  ])("%s on every screen that starts a session", async (_, can) => {
    hears = can;
    await enter();
    for (const [href, title] of [
      [askHref(RESULTS_REPO, null), "Ask for something else"], [askHref(RESULTS_REPO, ROW), "Ask about this"], [newHref(RESULTS_REPO), "New session"],
    ] as const) {
      goTo(href);
      await screen.findByRole("heading", { level: 1, name: title });
      fireEvent.click(await screen.findByRole("button", { name: "Record a voice clip" }));
      if (can) {
        await screen.findByRole("button", { name: "Stop recording" });
        press("Discard");
        await stopped();
      } else await screen.findByText(/needs an OpenAI key/);
    }
  });
});

describe("a session that starts with your voice", () => {
  const started: Answer = { status: 201, body: { state: "sent", at: NOW, thread_id: TALK.id } };
  const NEW = newHref(RESULTS_REPO);
  async function enterNew() {
    await enter();
    goTo(NEW);
    await screen.findByRole("heading", { level: 1, name: "New session" });
  }
  const to = `repos/${RESULTS_REPO}/sessions`;
  const opening = (upload: Upload) => {
    const [name, type, json] = upload.parts[0]!;
    // First, so the bot can refuse it before it reads any sound.
    expect([name, type]).toEqual(["start", "application/json"]);
    return JSON.parse(json) as unknown;
  };

  it("sends what it is about and set to, then the words, then the clips", async () => {
    reply = () => started;
    await enterNew();
    press(/^Effort/);
    press("Low");
    await clip("first");
    await clip("second");
    await write("Look at this");
    press("Send");
    await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
    expect(uploads).toHaveLength(1);
    expect(uploads[0]!.to).toBe(to);
    expect(opening(uploads[0]!)).toEqual({ about: { kind: "new" }, effort: "low" });
    expect(uploads[0]!.parts.slice(1)).toEqual([["text", "text/plain", "Look at this"], ["clip", WEBM, "first"], ["clip", WEBM, "second"]]);
    expect(texts).toEqual([]);
    await waitFor(() => expect(kept.size).toBe(0));
    goTo(NEW);
    await screen.findByRole("heading", { level: 1, name: "New session" });
    expect(chips()).toEqual([]);
  });

  it("keeps its clips and settings when one had no words, and goes without that one", async () => {
    reply = () => refuse(400, "bad_request", "Voice clip 1 has no words in it, so nothing was sent.");
    await enterNew();
    press(/^Mode(?!l)/);
    press("Build");
    await clip("silence");
    await clip("words");
    press("Send");
    await screen.findByText(/Voice clip 1 has no words in it/);
    expect(window.location.hash).toBe(NEW);
    reply = () => started;
    press("Remove clip 1");
    press("Try again");
    await waitFor(() => expect(uploads).toHaveLength(2));
    expect(uploads[1]!.id).toBe(uploads[0]!.id);
    expect(opening(uploads[1]!)).toEqual({ about: { kind: "new" }, mode: "build" });
    expect(uploads[1]!.parts.slice(1)).toEqual([["clip", WEBM, "words"]]);
    await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
  });

  it("asks about what a Live page shows as well", async () => {
    reply = () => started;
    await enter();
    goTo(askHref(RESULTS_REPO, ROW));
    await screen.findByRole("heading", { level: 1, name: "Ask about this" });
    await clip("why is it off");
    press("Send");
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(uploads[0]!.to).toBe(to);
    expect(opening(uploads[0]!)).toEqual({ about: { kind: "row", ...ROW } });
  });
});

describe("a voice message that did not get out", () => {
  const stuck = () => screen.findByRole("region", { name: "Not sent" });
  /** Those that go again by themselves. */
  const notYet = () => screen.findByRole("region", { name: "Not sent yet" });
  const bubble = () => within(screen.getByRole("region", { name: "Sent from here" }));
  const NO_WORDS = "Voice clip 1 has no words in it, so nothing was sent.";

  it("says which clip it was, and goes without that one", async () => {
    await enter();
    await clip("silence", 4);
    await clip("words", 9);
    reply = () => refuse(400, "bad_request", NO_WORDS);
    press("Send");
    const row = within(await stuck());
    expect(row.getByText(NO_WORDS)).toBeTruthy();
    expect(row.getByText(/2 voice clips, 13s/)).toBeTruthy();
    fireEvent.click(row.getByRole("link", { name: "Open" }));
    await field();
    reply = () => sent;
    fireEvent.click(bubble().getByRole("button", { name: "Remove clip 1" }));
    fireEvent.click(bubble().getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(uploads).toHaveLength(2));
    expect(uploads[1]).toEqual({ ...uploads[0]!, parts: [["clip", WEBM, "words"]] });
    await waitFor(() => expect(kept.size).toBe(0));
  });

  it("is gone with its last clip, or when you remove it", async () => {
    await enter();
    reply = down;
    for (const name of ["Remove clip 1", "Remove"]) {
      await clip("words");
      press("Send");
      await notYet();
      await open();
      fireEvent.click(bubble().getByRole("button", { name }));
      expect(screen.queryByRole("region", { name: "Sent from here" })).toBeNull();
      await waitFor(() => expect(kept.size).toBe(0));
    }
  });

  it("is not uploaded again when it did arrive", async () => {
    await enter();
    reply = down;
    await clip("words");
    press("Send");
    expect(within(await notYet()).getByText(GOES)).toBeTruthy();
    await open();
    await waitFor(() => expect(bubble().getByText(GOES)).toBeTruthy());
    const before = uploads.length;
    fate = { body: { state: "sent", at: NOW, thread_id: TALK.id } };
    fireEvent.click(bubble().getByRole("button", { name: "Try again" }));
    await home();
    await waitFor(() => expect(screen.queryByRole("region", { name: /^Not sent/ })).toBeNull());
    expect(uploads).toHaveLength(before);
  });

  it("says so when the phone lost a clip", async () => {
    await enter();
    await clip("one");
    await clip("two");
    await waitFor(() => expect(kept.size).toBe(2));
    kept.delete([...kept.keys()][1]!);
    await enter();
    await screen.findByText("Lost");
    press("Send");
    expect(within(await stuck()).getByText(lostClip(2, 2))).toBeTruthy();
    expect(uploads).toEqual([]);
  });

  it("is not given up on while the bot still can say what happened", async () => {
    await enter();
    await clip("a long one", 500);
    reply = () => new Promise(() => {});
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    // The browser's own is not one of the fake timers.
    vi.spyOn(AbortSignal, "timeout").mockImplementation((after) => {
      const end = new AbortController();
      setTimeout(() => end.abort(), after);
      return end.signal;
    });
    press("Send");
    const failed = () => screen.queryByRole("region", { name: /^Not sent/ });
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await wait(31_000);
    expect(uploads).toHaveLength(1);
    expect(failed()).toBeNull();
    await wait(UPLOAD_TIMEOUT - 32_000);
    expect(failed()).toBeNull();
    // Then it is, and goes again by itself.
    await wait(2_000);
    expect(uploads).toHaveLength(2);
    expect(uploads[1]).toEqual(uploads[0]);
  });

  it("waits for the one before it", async () => {
    await enter();
    const answers: ((answer: Answer) => void)[] = [];
    reply = () => new Promise((done) => answers.push(done));
    for (const says of ["first", "second"]) {
      await clip(says);
      press("Send");
      await home();
      await open();
    }
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(bubble().getAllByText("Sending, and the bot writes out your voice")).toHaveLength(2);
    await act(async () => answers[0]!(refuse(503, "unavailable", "The bot can't take messages right now.")));
    await waitFor(() => expect(uploads).toHaveLength(2));
    expect(uploads[1]!.parts[0]![2]).toBe("second");
  });
});

it("clips that belong to nothing are thrown away at the start, and no others", async () => {
  await enter();
  await clip("mine");
  await waitFor(() => expect(kept.size).toBe(1));
  const [mine] = kept.keys();
  kept.set("left-behind", { kind: WEBM, sound: new ArrayBuffer(3) });
  await enter();
  await waitFor(() => expect([...kept.keys()]).toEqual([mine]));
});
