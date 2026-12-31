import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FileKind, InterruptOffer, ThreadResponse } from "../contract";
import { fakeId, fileKinds, NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { busyHome, summaries } from "../fixtures/home";
import { RESULTS_REPO } from "../fixtures/live";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { lostFile, lostPicture } from "./lib/outbox";
import { MAX_FILES } from "./lib/files";
import { MAX_PICTURE_BYTES, MAX_PICTURES, NoPicture, prepare } from "./lib/pictures";
import { homeHref, newHref, threadHref } from "./lib/router";
import { media } from "./test-media";
import { fakeIndexedDB, fakeMicrophone } from "./test-voice";

/** Pictures and files with a message, from what was picked up to what is sent to the bot. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const TALK = summaries.find((t) => t.id === fakeId(399))!;
type Answer = { status?: number; body: unknown };
const sent: Answer = { body: { state: "sent", at: NOW } };
const refuse = (status: number, code: string, message: string): Answer => ({ status, body: { error: { code, message } } });
const down = () => Promise.reject(new TypeError("Failed to fetch"));

interface Upload {
  id: string | null;
  path: string;
  parts: [string, string, string][];
  /** Of the files, in order. */
  names: string[];
}
let uploads: Upload[];
let texts: unknown[];
let reply: () => Answer | Promise<Answer>;
let hears: boolean;
/** The files the bot takes. One from before files does not say. */
let kinds: FileKind[] | undefined;
let busy: InterruptOffer | null;
let database: ReturnType<typeof fakeIndexedDB>;
/** The addresses of pictures that are shown. */
let urls: Map<string, Blob>;
/** How large the browser finds a picture that starts like this. Without one it can't open it. */
let sizes: [string, number, number][];
/** How many bytes a canvas makes of it. */
let weigh: (kind: string, quality: number | undefined) => number;
/** What was done on the canvas, in order. */
let drawn: string[];
/** No picture opens before this. */
let gate: Promise<void>;

const JPEG = "\xff\xd8\xff\xe0";
const PNG = "\x89PNG\r\n\x1a\n";
const GIF = "GIF89a";
const WEBP = "RIFF\0\0\0\0WEBP";
const HEIC = "\0\0\0\x18ftypheic";
const bytes = (text: string) => Uint8Array.from(text, (letter) => letter.charCodeAt(0));
/** A file with a name and a type that need not be right. */
const file = (says: string, name = "photo.jpg", type = "image/jpeg") => new File([bytes(says)], name, { type });
const read = async (blob: Blob) => String.fromCharCode(...new Uint8Array(await blob.slice(0, 200).arrayBuffer()));

/** What jsdom has not got: something that opens a picture and something to draw it on. */
class FakeImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  naturalWidth = 0;
  naturalHeight = 0;
  says = "";
  set src(url: string) {
    void read(urls.get(url)!).then(async (says) => {
      await gate;
      const [, width, height] = sizes.find(([start]) => says.startsWith(start)) ?? [];
      if (!width || !height) return this.onerror?.();
      Object.assign(this, { naturalWidth: width, naturalHeight: height, says });
      this.onload?.();
    });
  }
}

beforeEach(() => {
  history.replaceState(null, "", "#/");
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  [uploads, texts, drawn] = [[], [], []];
  urls = new Map();
  reply = () => sent;
  hears = true;
  kinds = fileKinds;
  busy = null;
  gate = Promise.resolve();
  sizes = [[JPEG, 4000, 3000], [PNG, 1080, 2340], [GIF, 320, 200], [WEBP, 800, 600]];
  weigh = () => 100;
  database = fakeIndexedDB();
  vi.stubGlobal("indexedDB", database.indexedDB);
  let nr = 0;
  URL.createObjectURL = (blob) => {
    urls.set(`blob:${++nr}`, blob as Blob);
    return `blob:${nr}`;
  };
  URL.revokeObjectURL = (url) => void urls.delete(url);
  vi.stubGlobal("Image", FakeImage);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    return {
      drawImage: (image: FakeImage, x: number, y: number, width: number, height: number) =>
        drawn.push(`${image.says.slice(image.says.indexOf("|") + 1)} at ${x},${y} ${width}x${height}`),
      fillRect: () => drawn.push("white"),
    } as unknown as CanvasRenderingContext2D;
  } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (this: HTMLCanvasElement, done, kind, quality) {
    const says = `${this.width}x${this.height} ${drawn.at(-1) === "white" ? drawn.at(-2) : drawn.at(-1)}`;
    done(new Blob([bytes(says.padEnd(weigh(kind!, quality as number | undefined)))], { type: kind }));
  });
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    const { status = 200, body } = await answer(path, init);
    return new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function answer(path: string, init: RequestInit): Promise<Answer> {
  if (init.body instanceof FormData) {
    const parts = await Promise.all(
      [...init.body].map(async ([name, value]): Promise<[string, string, string]> => {
        const part = value as File;
        return [name, part.type, (await read(part)).trimEnd()];
      }),
    );
    const names = init.body.getAll("file").map((part) => (part as File).name);
    uploads.push({ id: /[0-9a-f]{32}/.exec(path)?.[0] ?? null, path: path.replace(/[0-9a-f]{32}/, "ID"), parts, names });
    return reply();
  }
  if (init.method === "POST") {
    texts.push(JSON.parse(String(init.body)));
    return sent;
  }
  if (path === "home") return { body: busyHome };
  if (path === `repos/${RESULTS_REPO}`) return { body: { ...(await fixtureData.repo(RESULTS_REPO)), voice: hears, files: kinds } };
  if (path.startsWith(`threads/${TALK.id}?`)) {
    return { body: { ...((await fixtureData.thread(TALK.id, { limit: 300 })) as ThreadResponse), voice: hears, files: kinds, interrupt: busy } };
  }
  return refuse(404, "not_found", "The bot has nothing with this id.");
}

const goTo = (href: string) => act(() => void (window.location.hash = href));
const field = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
const home = () => screen.findByRole("heading", { level: 2, name: "Inbox" });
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
  await home();
  await open();
}
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const press = (name: string | RegExp) => fireEvent.click(button(name));
const write = async (text: string) => fireEvent.change(await field(), { target: { value: text } });
const fields = () => [...document.querySelectorAll<HTMLInputElement>("input[type=file]")];
const paper = (says: string, name: string, type = "") => new File([bytes(says)], name, { type });
const drop = (...files: File[]) =>
  fireEvent.drop(document.body, { dataTransfer: { files, types: ["Files"], getData: () => "" } });
/** The same for files. */
const pickFiles = (...files: File[]) => fireEvent.change(fields()[2]!, { target: { files } });
const rows = (name = "Files to send") =>
  within(screen.getByRole("list", { name })).getAllByRole("listitem").map((row) => row.textContent);
/** As if the picker of the system came back with these. */
const pick = (...files: File[]) => fireEvent.change(fields()[0]!, { target: { files } });
const shown = (name = "Pictures to send") => {
  const list = screen.queryByRole("list", { name });
  return list ? within(list).getAllByRole("listitem").length : 0;
};
const ready = (count: number) =>
  waitFor(() => {
    expect(screen.queryByText("Adding it")).toBeNull();
    expect(shown()).toBe(count);
  });
const pictures = (upload: Upload | undefined) => upload?.parts.filter(([name]) => name === "picture").map(([, , says]) => says);

describe("a picture that is made ready", () => {
  it("is made smaller, and drawn again so that nothing a camera wrote in it is sent", async () => {
    const { data, width, height } = await prepare(file(`${JPEG}|here is where it was taken`));
    expect([data.type, width, height]).toEqual(["image/jpeg", 2560, 1920]);
    expect(drawn[0]).toBe("here is where it was taken at 0,0 2560x1920");
    // The same for one that was small enough.
    sizes = [[JPEG, 640, 480]];
    drawn = [];
    const small = await prepare(file(`${JPEG}|small`));
    expect([small.data.type, small.width, small.height]).toEqual(["image/jpeg", 640, 480]);
    expect(drawn[0]).toBe("small at 0,0 640x480");
    expect((await read(small.data)).startsWith(JPEG)).toBe(false);
  });

  it("stays sharp when it is a drawing or a screenshot, unless that gets too large", async () => {
    for (const start of [PNG, WEBP]) expect((await prepare(file(start))).data.type).toBe("image/png");
    expect(drawn).not.toContain("white");
    weigh = (kind) => (kind === "image/png" ? 3_000_001 : 100);
    expect((await prepare(file(PNG))).data.type).toBe("image/jpeg");
    expect(drawn.at(-1)).toBe("white");
  });

  it("goes by what is in it, and not by its name or type", async () => {
    expect((await prepare(file(PNG, "photo.jpg", "image/jpeg"))).data.type).toBe("image/png");
    sizes.push([HEIC, 3024, 4032]);
    const { data, width, height } = await prepare(file(HEIC, "IMG.HEIC", ""));
    expect([data.type, width, height]).toEqual(["image/jpeg", 1920, 2560]);
  });

  it("gets less sharp before it is too large to send", async () => {
    const tried: (number | undefined)[] = [];
    weigh = (_, quality) => (tried.push(quality), quality! > 0.6 ? MAX_PICTURE_BYTES + 1 : 100);
    expect((await prepare(file(JPEG))).data.size).toBe(100);
    expect(tried).toEqual([0.9, 0.75, 0.5]);
    weigh = () => MAX_PICTURE_BYTES + 1;
    await expect(prepare(file(JPEG))).rejects.toBeInstanceOf(NoPicture);
  });

  it("stays as it is when it moves, and is refused when that is too large", async () => {
    const { data, width, height } = await prepare(file(`${GIF} moves`, "cat.gif", "image/gif"));
    expect([data.type, width, height, await read(data)]).toEqual(["image/gif", 320, 200, `${GIF} moves`]);
    expect(drawn).toEqual([]);
    const large = file(GIF.padEnd(MAX_PICTURE_BYTES + 1), "long.gif", "image/gif");
    await expect(prepare(large)).rejects.toThrow('"long.gif" is too large. A GIF can be 8 MB at most.');
  });

  it("says which one this browser can't open", async () => {
    await expect(prepare(file(HEIC, "IMG_1.HEIC", "image/heic"))).rejects.toThrow(/can't open "IMG_1.HEIC"/);
    await expect(prepare(new Blob([bytes("no picture")]))).rejects.toThrow(/can't open that picture/);
    // And leaves no address behind.
    expect(urls.size).toBe(0);
  });
});

describe("pictures with a message", () => {
  it("go out together with the words and the clips, in the order they were added", async () => {
    const mic = fakeMicrophone();
    HTMLMediaElement.prototype.pause = () => {};
    await enter();
    pick(file(`${JPEG}|one`), file(`${PNG}|two`));
    await ready(2);
    await write("Look at these");
    mic.says = "sound";
    press("Record a voice clip");
    await screen.findByRole("button", { name: "Stop recording" });
    mic.wait(5);
    press("Stop recording");
    await screen.findByRole("button", { name: /Play clip 1/ });
    pick(file(`${JPEG}|three`));
    await ready(3);
    expect(uploads).toEqual([]);
    press("Send");
    await home();
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(uploads[0]!.path).toBe(`threads/${TALK.id}/voice/ID`);
    expect(uploads[0]!.parts.map(([name, type]) => [name, type])).toEqual([
      ["text", "text/plain"], ["clip", "audio/webm;codecs=opus"],
      ["picture", "image/jpeg"], ["picture", "image/png"], ["picture", "image/jpeg"],
    ]);
    expect(pictures(uploads[0])).toEqual([
      "2560x1920 one at 0,0 2560x1920", "1080x2340 two at 0,0 1080x2340", "2560x1920 three at 0,0 2560x1920",
    ]);
    // They stay to be looked at until the session itself has the message.
    await open();
    expect(shown()).toBe(0);
    expect(shown("Pictures")).toBe(3);
    expect(database.pictures.size).toBe(3);
  });

  it("are enough without words, also when the bot can't write out voice", async () => {
    hears = false;
    await enter();
    expect(button("Send").disabled).toBe(true);
    pick(file(`${JPEG}|only this`));
    await ready(1);
    press("Send");
    await waitFor(() => expect(uploads.map((u) => u.parts.map(([name]) => name))).toEqual([["picture"]]));
    expect(texts).toEqual([]);
  });

  it("wait in the draft, also after the page was closed, and go when you take them out", async () => {
    await enter();
    pick(file(`${JPEG}|one`), file(`${JPEG}|two`));
    await ready(2);
    await waitFor(() => expect(database.pictures.size).toBe(2));
    await enter();
    await ready(2);
    await waitFor(() => expect(screen.getByRole("img", { name: "Picture 2" }).getAttribute("src")).toMatch(/^blob:/));
    press("Remove picture 1");
    expect(shown()).toBe(1);
    await waitFor(() => expect(database.pictures.size).toBe(1));
    press("Send");
    await waitFor(() => expect(pictures(uploads[0])).toEqual(["2560x1920 two at 0,0 2560x1920"]));
    // No address outlives what showed it.
    cleanup();
    expect(urls.size).toBe(0);
  });

  it("start a session", async () => {
    reply = () => ({ status: 201, body: { state: "sent", at: NOW, thread_id: TALK.id } });
    await enter();
    goTo(newHref(RESULTS_REPO));
    await screen.findByRole("heading", { level: 1, name: "New session" });
    pick(file(`${JPEG}|one`));
    await ready(1);
    await write("What is this?");
    press("Send");
    await waitFor(() => expect(window.location.hash).toBe(threadHref(TALK.id)));
    expect(uploads[0]!.path).toBe(`repos/${RESULTS_REPO}/sessions/ID/voice`);
    expect(uploads[0]!.parts.map(([name]) => name)).toEqual(["start", "text", "picture"]);
  });

  it("say why one was not added, and keep the others", async () => {
    kinds = undefined;
    await enter();
    await write("Look");
    pick(file(`${JPEG}|one`), file("words", "notes.txt", "text/plain"), file(HEIC, "IMG_1.HEIC", "image/heic"), file(`${JPEG}|two`));
    // What is on its way can't be left behind by a quick tap.
    expect(button("Send").disabled).toBe(true);
    await ready(2);
    expect(button("Send").disabled).toBe(false);
    await screen.findByText(/Only pictures can go with a message.*can't open "IMG_1.HEIC"/);
    press("Remove picture 1");
    expect(screen.queryByText(/Only pictures can go/)).toBeNull();
  });

  it("are still coming when you look at something else and are back before they are there", async () => {
    await enter();
    await write("Look");
    let open_ = () => {};
    gate = new Promise((done) => (open_ = done));
    pick(...Array.from({ length: MAX_PICTURES - 1 }, (_, nr) => file(`${JPEG}|${nr}`)));
    goTo(homeHref());
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull());
    await open();
    expect(shown()).toBe(MAX_PICTURES - 1);
    expect(button("Send").disabled).toBe(true);
    // Those count for the most there can be.
    pick(file(`${JPEG}|a`), file(`${JPEG}|b`));
    open_();
    await ready(MAX_PICTURES);
    await screen.findByText(/10 pictures is the most/);
    press("Send");
    await waitFor(() => expect(pictures(uploads[0])).toHaveLength(MAX_PICTURES));
    expect(screen.queryByText(/10 pictures is the most/)).toBeNull();
  });

  it("stop at ten, and at what one message can hold", async () => {
    await enter();
    pick(...Array.from({ length: MAX_PICTURES + 1 }, (_, nr) => file(`${JPEG}|${nr}`)));
    await ready(MAX_PICTURES);
    await screen.findByText(/10 pictures is the most/);
    press("Send");
    await waitFor(() => expect(pictures(uploads[0])).toHaveLength(MAX_PICTURES));
    await home();
    await open();
    weigh = () => 7_000_000;
    pick(file(`${JPEG}|a`), file(`${JPEG}|b`), file(`${JPEG}|c`), file(`${JPEG}|d`));
    await ready(4);
    await screen.findByText(/too much for one message/);
    expect(button("Send").disabled).toBe(true);
    press("Remove picture 4");
    expect(button("Send").disabled).toBe(false);
  });

  it("are kept in the page by a browser that stores nothing, which says so", async () => {
    vi.stubGlobal("indexedDB", { open: () => { throw new Error("Not here"); } });
    await enter();
    pick(file(`${JPEG}|one`));
    await ready(1);
    await screen.findByText(/It is lost when you close this page/);
    press("Send");
    await waitFor(() => expect(pictures(uploads[0])).toHaveLength(1));
  });
});

describe("a message with pictures that did not get out", () => {
  const bubble = () => within(screen.getByRole("region", { name: "Sent from here" }));

  it("keeps them, goes again with the same ones, and can go without one", async () => {
    reply = down;
    await enter();
    pick(file(`${JPEG}|one`), file(`${JPEG}|two`));
    await ready(2);
    press("Send");
    const stuck = within(await screen.findByRole("region", { name: "Not sent yet" }));
    stuck.getByText("2 pictures");
    // After the page was closed too.
    await enter();
    expect(shown("Pictures")).toBe(2);
    fireEvent.click(bubble().getByRole("button", { name: "Remove picture 1" }));
    reply = () => sent;
    fireEvent.click(bubble().getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(pictures(uploads.at(-1))).toEqual(["2560x1920 two at 0,0 2560x1920"]));
    expect(pictures(uploads[0])).toEqual(["2560x1920 one at 0,0 2560x1920", "2560x1920 two at 0,0 2560x1920"]);
    expect(new Set(uploads.map(({ id }) => id)).size).toBe(1);
    await waitFor(() => expect(database.pictures.size).toBe(1));
  });

  it("is gone with the last of what was in it", async () => {
    reply = () => refuse(415, "bad_request", "The bot can't take this kind of picture.");
    await enter();
    pick(file(`${JPEG}|one`));
    await ready(1);
    press("Send");
    await screen.findByRole("region", { name: "Not sent" });
    await open();
    bubble().getByText(/can't take this kind of picture/);
    fireEvent.click(bubble().getByRole("button", { name: "Remove picture 1" }));
    expect(screen.queryByRole("region", { name: "Sent from here" })).toBeNull();
    await waitFor(() => expect(database.pictures.size).toBe(0));
  });

  it("says so when a picture is lost, and sends nothing without it", async () => {
    reply = down;
    await enter();
    pick(file(`${JPEG}|one`), file(`${JPEG}|two`));
    await ready(2);
    press("Send");
    await waitFor(() => expect(database.pictures.size).toBe(2));
    await screen.findByRole("region", { name: "Not sent yet" });
    const before = uploads.length;
    database.pictures.delete([...database.pictures.keys()][1]!);
    // It tries by itself, and then it needs you.
    await enter();
    await bubble().findByText("Lost");
    await screen.findByText(lostPicture(2, 2));
    fireEvent.click(bubble().getByRole("button", { name: "Try again" }));
    await home();
    await screen.findByText(lostPicture(2, 2));
    expect(uploads).toHaveLength(before);
  });
});

const clicks = () => vi.spyOn(HTMLInputElement.prototype, "click").mockImplementation(() => {});

describe("the ways to add something", () => {
  it("opens the files of a computer at once", async () => {
    await enter();
    const opened = clicks();
    press("Add pictures or files");
    expect(opened.mock.contexts).toEqual([fields()[2]]);
    expect(screen.queryByRole("group", { name: /^Add/ })).toBeNull();
    expect(fields().map((f) => [f.accept, f.multiple, f.getAttribute("capture")])).toEqual([
      ["image/*", true, null], ["image/*", false, "environment"], ["", true, null],
    ]);
  });

  it("asks on a phone whether to take a picture or to pick some, or a file", async () => {
    media((query) => query === "(pointer: coarse)");
    await enter();
    const opened = clicks();
    press("Add pictures or files");
    expect(button("Add pictures or files").getAttribute("aria-expanded")).toBe("true");
    screen.getByRole("group", { name: "Add pictures or files from" });
    expect(opened).not.toHaveBeenCalled();
    for (const [at, way] of ["Camera", "Photos", "File"].entries()) {
      if (at > 0) press("Add pictures or files");
      press(way);
    }
    expect(opened.mock.contexts).toEqual([fields()[1], fields()[0], fields()[2]]);
    expect(button("Add pictures or files").getAttribute("aria-expanded")).toBe("false");
  });

  it("offers only pictures when the bot is from before files", async () => {
    kinds = undefined;
    media((query) => query === "(pointer: coarse)");
    await enter();
    press("Add pictures");
    expect(within(screen.getByRole("group", { name: "Add pictures from" })).getAllByRole("button")).toHaveLength(2);
    expect(fields()).toHaveLength(2);
    drop(paper("plain", "notes.txt", "text/plain"));
    await screen.findByText("Only pictures can go with a message.");
  });

  const clipboard = (files: File[], data: Record<string, string> = {}) => ({
    files, types: [...Object.keys(data), ...(files.length > 0 ? ["Files"] : [])], getData: (kind: string) => data[kind] ?? "",
  });

  it("takes a pasted picture, and leaves pasted words alone", async () => {
    await enter();
    const words = await field();
    expect(fireEvent.paste(words, { clipboardData: clipboard([], { "text/plain": "hi" }) })).toBe(true);
    // A spreadsheet has a picture of its cells next to them.
    const cells = clipboard([file(PNG)], { "text/plain": "1\t2", "text/html": "<table>" });
    expect(fireEvent.paste(words, { clipboardData: cells })).toBe(true);
    expect(shown()).toBe(0);
    expect(fireEvent.paste(words, { clipboardData: clipboard([file(PNG)], { "text/html": "<img>" }) })).toBe(false);
    await ready(1);
    expect(fireEvent.paste(document.body, { clipboardData: clipboard([file(PNG)]) })).toBe(false);
    await ready(2);
  });

  it("takes dropped ones, and never leaves the page for a file", async () => {
    await enter();
    const over = createEvent.dragOver(document.body, { dataTransfer: clipboard([file(PNG)]) });
    fireEvent(document.body, over);
    expect(over.defaultPrevented).toBe(true);
    screen.getByText("Drop to add");
    fireEvent.dragLeave(document.body, { relatedTarget: null });
    expect(screen.queryByText("Drop to add")).toBeNull();
    fireEvent.dragOver(document.body, { dataTransfer: clipboard([file(PNG)]) });
    expect(fireEvent.drop(document.body, { dataTransfer: clipboard([file(PNG)]) })).toBe(false);
    expect(screen.queryByText("Drop to add")).toBeNull();
    await ready(1);
    // Words that are dragged into the field are none of this.
    expect(fireEvent.drop(await field(), { dataTransfer: clipboard([], { "text/plain": "hi" }) })).toBe(true);
  });
});

describe("files with a message", () => {
  const bubble = () => within(screen.getByRole("region", { name: "Sent from here" }));

  it("go as they are, under their own names and after the pictures", async () => {
    await enter();
    await write("Look at these");
    pickFiles(paper("%PDF-1.4", "Berths of March.pdf", "application/pdf"), paper("a,b", "berths.csv", "text/csv"));
    await waitFor(() => expect(rows()).toEqual(["Berths of March.pdf, 8 B", "berths.csv, 3 B"]));
    pick(file(`${JPEG}|one`));
    await ready(1);
    press("Send");
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(uploads[0]!.path).toBe(`threads/${TALK.id}/voice/ID`);
    expect(uploads[0]!.parts.map(([name, , says]) => [name, says])).toEqual([
      ["text", "Look at these"], ["picture", "2560x1920 one at 0,0 2560x1920"], ["file", "%PDF-1.4"], ["file", "a,b"],
    ]);
    expect(uploads[0]!.names).toEqual(["Berths of March.pdf", "berths.csv"]);
    await waitFor(() => expect(database.files.size).toBe(0));
  });

  it("start a session too", async () => {
    await enter();
    goTo(newHref(RESULTS_REPO));
    await waitFor(() => expect(fields()).toHaveLength(3));
    pickFiles(paper("x = 1", "code.py"));
    await waitFor(() => expect(rows()).toEqual(["code.py, 5 B"]));
    reply = () => ({ body: { state: "sent", at: NOW, thread_id: TALK.id } });
    press("Send");
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(uploads[0]!.parts.map(([name]) => name)).toEqual(["start", "file"]);
  });

  it("are pictures when that is what they are, and code when a phone takes it for a video", async () => {
    await enter();
    pickFiles(file(PNG, "berths.png", "image/png"), file(JPEG, "camera", ""), paper("let a = 1", "a.ts", "video/mp2t"), paper("A=1", ".env.local"));
    await ready(2);
    expect(rows()).toEqual(["a.ts, 9 B", ".env.local, 3 B"]);
  });

  it("are refused by name when the bot can't take them", async () => {
    await enter();
    const large = paper("x", "all.log");
    Object.defineProperty(large, "size", { value: 3 * 1024 * 1024 });
    const gone = paper("x", "gone.txt");
    gone.arrayBuffer = () => Promise.reject(new DOMException("", "NotReadableError"));
    drop(paper("x", "song.mp3", "audio/mpeg"), paper("MZ", "tool.exe"), large, paper("", "empty.txt"), gone);
    const notice = await screen.findByText(/song\.mp3/);
    expect(notice.textContent).toBe(
      '"song.mp3" was not added: the bot can\'t read this kind of file. "tool.exe" was not added: the bot can\'t read this kind of file. '
      + '"all.log" is 3.0 MB, and a text file can be 1 MB at most. "empty.txt" is empty, so it was not added. '
      + '"gone.txt" can\'t be read on this device, so it was not added.',
    );
    expect(button("Send").disabled).toBe(true);
    expect(screen.queryByRole("list", { name: "Files to send" })).toBeNull();
  });

  it("stop at ten, and at what one message can hold", async () => {
    await enter();
    pickFiles(...Array.from({ length: MAX_FILES + 1 }, (_, nr) => paper("x", `${nr}.txt`)));
    await screen.findByText(/10 files is the most/);
    expect(rows()).toHaveLength(MAX_FILES);
    press("Remove 9.txt");
    expect(screen.queryByText(/10 files is the most/)).toBeNull();
    const pdf = (name: string) => new File([new Uint8Array(13_000_000)], name);
    pickFiles(pdf("a.pdf"));
    await screen.findByRole("button", { name: "Remove a.pdf" });
    press("Remove 0.txt");
    expect(button("Send").disabled).toBe(false);
    pickFiles(pdf("b.pdf"));
    await screen.findByText(/This is 24\.8 MB, too much for one message/);
    expect(button("Send").disabled).toBe(true);
    press("Remove b.pdf");
    expect(button("Send").disabled).toBe(false);
  });

  it("are still there after the page was closed, and can be taken out of what did not get out", async () => {
    reply = down;
    await enter();
    pickFiles(paper("one", "one.txt"), paper("two", "two.txt"));
    await waitFor(() => expect(database.files.size).toBe(2));
    await enter();
    expect(rows()).toHaveLength(2);
    press("Send");
    within(await screen.findByRole("region", { name: "Not sent yet" })).getByText("2 files");
    const before = uploads.length;
    database.files.clear();
    await enter();
    expect(rows("Files")).toEqual(["one.txt, 3 B", "two.txt, 3 B"]);
    await screen.findByText(lostFile(1, 2));
    fireEvent.click(bubble().getByRole("button", { name: "Remove one.txt" }));
    fireEvent.click(bubble().getByRole("button", { name: "Remove two.txt" }));
    expect(screen.queryByRole("region", { name: "Sent from here" })).toBeNull();
    expect(uploads).toHaveLength(before);
  });

  it("say so in a browser that stores nothing", async () => {
    vi.stubGlobal("indexedDB", { open: () => { throw new Error("Not here"); } });
    await enter();
    pickFiles(paper("one", "one.txt"));
    await screen.findByText(/It is lost when you close this page/);
    press("Send");
    await waitFor(() => expect(uploads[0]?.names).toEqual(["one.txt"]));
  });
});

it("keeps the voice clips of a browser from before there were pictures", async () => {
  const to = TALK.id;
  database = fakeIndexedDB(new Map([["c".repeat(32), { kind: "audio/webm", sound: bytes("from before").buffer }]]));
  vi.stubGlobal("indexedDB", database.indexedDB);
  localStorage.setItem(`own-app:draft-clips:${to}`, JSON.stringify([{ id: "c".repeat(32), seconds: 9, bytes: 11 }]));
  await enter();
  await screen.findByRole("button", { name: /Play clip 1, 9s/ });
  pick(file(`${JPEG}|one`));
  await ready(1);
  press("Send");
  await waitFor(() => expect(uploads).toHaveLength(1));
  expect(uploads[0]!.parts.map(([name, , says]) => [name, says])).toEqual([
    ["clip", "from before"], ["picture", "2560x1920 one at 0,0 2560x1920"],
  ]);
});

it("says in front of the pictures that they interrupt what runs", async () => {
  busy = { allowed: true, why: null, lost: [] };
  await enter();
  pick(file(`${JPEG}|one`));
  await ready(1);
  press("Interrupt now");
  await waitFor(() => expect(uploads).toHaveLength(1));
  expect(uploads[0]!.path).toBe(`threads/${TALK.id}/voice/ID`);
  expect(uploads[0]!.parts.map(([name, , says]) => [name, says])).toEqual([
    ["how", '{"interrupt":true}'], ["picture", "2560x1920 one at 0,0 2560x1920"],
  ]);
});
