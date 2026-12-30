// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { readFileSync } from "node:fs";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { arrivalOf, dropKept, dropShared, lastShared, sharedPicture } from "./lib/worker";
import { MAX_PICTURE_BYTES, MAX_PICTURES } from "./lib/pictures";

/**
 * `public/worker.js` as it is sent, in a browser that is made up here, and next
 * to it the page that reads what it leaves behind. Both use the same store, so
 * a name that only one of them knows is noticed.
 */

const CODE = readFileSync("public/worker.js", "utf8");
const SCOPE = "https://bot.example.ts.net:8443/";

type Handler = (event: Record<string, unknown>) => void;
let on: Record<string, Handler>;
let stores: Map<string, Map<string, Response>>;
let shown: { title: string; options: { body: string; data: { to: string } } }[];
let pages: { url: string; focus: () => Promise<void>; postMessage: (said: unknown) => void }[];
let said: unknown[];
let opened: string[];
let refuses: boolean;
let full: boolean;
const skipWaiting = vi.fn();

const cache = (name: string) => {
  const all = stores.get(name) ?? new Map<string, Response>();
  stores.set(name, all);
  return {
    put: async (url: string, response: Response) => {
      if (full) throw new DOMException("No room", "QuotaExceededError");
      all.delete(url);
      all.set(url, response);
    },
    keys: async () => [...all.keys()].map((url) => ({ url })),
    delete: async (one: string | { url: string }) => all.delete(typeof one === "string" ? one : one.url),
  };
};
const names = () => [...(stores.get("own-app-worker")?.keys() ?? [])].map((url) => url.slice(SCOPE.length));

beforeEach(() => {
  on = {};
  stores = new Map();
  shown = [];
  pages = [];
  said = [];
  opened = [];
  refuses = false;
  full = false;
  skipWaiting.mockClear();
  vi.stubGlobal("caches", {
    open: async (name: string) => cache(name),
    match: async (url: string, { cacheName }: { cacheName: string }) => stores.get(cacheName)?.get(url)?.clone(),
    delete: async (name: string) => stores.delete(name),
  });
  const self = {
    addEventListener: (name: string, handler: Handler) => void (on[name] = handler),
    skipWaiting,
    registration: {
      scope: SCOPE,
      showNotification: async (title: string, options: (typeof shown)[number]["options"]) => {
        if (refuses) throw new TypeError("No permission");
        shown.push({ title, options });
      },
    },
    clients: { matchAll: async () => pages, openWindow: async (url: string) => void opened.push(url) },
  };
  // The Response of Node can't read a file of jsdom, or lead to an address like these.
  const answers = {
    json: (value: unknown) => new Response(JSON.stringify(value)),
    redirect: (url: string, status: number) => ({ url, status }),
  };
  const Answer = Object.assign(function (file: File, init: ResponseInit) {
    return new Response(file.name, init);
  }, answers);
  new Function("self", "Response", CODE)(self, Answer);
});

const page = (url = SCOPE) => ({ url, focus: vi.fn(async () => {}), postMessage: (one: unknown) => void said.push(one) });
const wait = async (name: string, event: Record<string, unknown>) => {
  const work: Promise<unknown>[] = [];
  on[name]!({ ...event, waitUntil: (one: Promise<unknown>) => work.push(one) });
  await Promise.all(work);
};
const ping = (value: unknown) =>
  wait("push", { data: { json: () => (typeof value === "string" ? (JSON.parse(value) as unknown) : value) } });

describe("a ping", () => {
  it("is shown, noted down and told to the open pages", async () => {
    pages = [page()];
    await ping({ v: 1, id: "one", title: "Test", body: "Notifications reach this device.", to: "#/devices" });
    expect(shown).toHaveLength(1);
    expect(shown[0]).toMatchObject({ title: "Test", options: { body: "Notifications reach this device.", data: { to: "#/devices" } } });
    expect(said).toEqual([{ kind: "arrived", id: "one" }]);
    const arrival = await arrivalOf("one");
    expect(arrival).toMatchObject({ id: "one", shown: true });
    expect(Math.abs(arrival!.at - Date.now() / 1000)).toBeLessThan(5);
    expect(await arrivalOf("another")).toBeNull();
  });

  it("is noted down as well when the browser could not show it", async () => {
    refuses = true;
    await ping({ id: "one", title: "Test" });
    expect(await arrivalOf("one")).toMatchObject({ shown: false });
  });

  it("still shows something when it can't be read", async () => {
    for (const odd of ["{", "null", "7", { title: 3, body: null, to: ["#/devices"], id: "../shared" }]) await ping(odd);
    await wait("push", { data: null });
    expect(shown).toHaveLength(5);
    for (const { title, options } of shown) {
      expect([title, options.body, options.data.to]).toEqual(["Own app", "Something is new.", "#/"]);
    }
    expect(names()).toEqual([]);
  });

  it("keeps only the last ten", async () => {
    for (let n = 0; n < 13; n++) await ping({ id: `n${n}` });
    expect(names()).toHaveLength(10);
    expect(await arrivalOf("n2")).toBeNull();
    expect(await arrivalOf("n12")).not.toBeNull();
  });
});

describe("a tap on it", () => {
  const tap = async (to: unknown) => {
    const close = vi.fn();
    await wait("notificationclick", { notification: { close, data: { to } } });
    expect(close).toHaveBeenCalledOnce();
  };

  it("goes to the open window, or to a new one", async () => {
    const open = page();
    pages = [page("https://bot.example.ts.net:9000/"), open];
    await tap("#/devices");
    expect(open.focus).toHaveBeenCalledOnce();
    expect(said).toEqual([{ kind: "open", to: "#/devices" }]);
    expect(opened).toEqual([]);
    pages = [];
    await tap("#/devices");
    expect(opened).toEqual([`${SCOPE}#/devices`]);
  });

  it("opens a new one when the old one can't come to the front", async () => {
    pages = [{ ...page(), focus: async () => Promise.reject(new Error("closed")) }];
    await tap("#/devices");
    expect(opened).toEqual([`${SCOPE}#/devices`]);
  });

  it("never leads out of the app", async () => {
    for (const bad of ["https://example.org/", "//example.org", "javascript:alert(1)", "devices", undefined, 5]) await tap(bad);
    expect(new Set(opened)).toEqual(new Set([`${SCOPE}#/`]));
  });
});

type Form = Record<string, string | File[]>;
async function share(form: Form | null) {
  let answer: Promise<unknown> | null = null;
  const formData = async () => {
    if (form === null) throw new TypeError("Could not read it");
    return {
      get: (name: string) => form[name] ?? null,
      getAll: (name: string) => form[name] ?? [],
    };
  };
  on.fetch!({
    request: { method: "POST", url: `${SCOPE}share`, formData },
    respondWith: (one: Promise<unknown>) => void (answer = one),
  });
  expect(answer).not.toBeNull();
  return answer as unknown as Promise<unknown>;
}
const file = (size = 3, type = "image/png", name = "a.png") => {
  const one = new File(["x".repeat(3)], name, { type });
  Object.defineProperty(one, "size", { value: size });
  return one;
};
const TAKEN = { url: `${SCOPE}#/share`, status: 303 };
const AGAIN = { url: `${SCOPE}#/share/again`, status: 303 };

describe("what another app shares", () => {
  it("is the only thing it answers", () => {
    const respondWith = vi.fn();
    for (const [method, url] of [
      ["GET", SCOPE], ["GET", `${SCOPE}index.html`], ["GET", `${SCOPE}assets/index-abc.js`], ["GET", `${SCOPE}share`],
      ["GET", `${SCOPE}api/v1/home`], ["POST", `${SCOPE}api/v1/push/test`], ["POST", SCOPE], ["POST", `${SCOPE}share/`],
      ["POST", `${SCOPE}share?a=1`], ["POST", "https://example.org/share"], ["PUT", `${SCOPE}share`],
    ]) on.fetch!({ request: { method, url }, respondWith });
    expect(respondWith).not.toHaveBeenCalled();
  });

  it("is kept for the page", async () => {
    expect(await share({ title: "A title", text: "https://example.org/a", url: "", pictures: [file()] })).toEqual(TAKEN);
    const shared = (await lastShared())!;
    expect(shared).toMatchObject({
      title: "A title", text: "https://example.org/a", url: "", cut: false, pictures: 1, left_out: 0,
    });
    expect((await sharedPicture(shared.id, 0))!.type).toBe("image/png");
    expect(await sharedPicture(shared.id, 1)).toBeNull();
  });

  it("is only the last one, and an arrival stays next to it", async () => {
    await ping({ id: "one" });
    await Promise.all([share({ text: "first", pictures: [file(), file()] }), share({ text: "second", pictures: [file()] })]);
    const shared = (await lastShared())!;
    expect(shared.text).toBe("second");
    expect(names().sort()).toEqual(["worker/arrived/one", "worker/shared", `worker/shared/${shared.id}/0`].sort());
    await dropShared();
    expect(await lastShared()).toBeNull();
    expect(names()).toEqual(["worker/arrived/one"]);
    await dropKept();
    expect(names()).toEqual([]);
  });

  it("has a limit, and says what is missing", async () => {
    const limits = /MAX_PICTURES = (\d+);\nconst MAX_PICTURE_BYTES = ([\d_]+);/.exec(CODE)!;
    expect(limits.slice(1).map((n) => Number(n.replaceAll("_", "")))).toEqual([MAX_PICTURES, MAX_PICTURE_BYTES]);
    await share({
      title: "t".repeat(10_001),
      text: "x".repeat(10_000),
      pictures: [file(MAX_PICTURE_BYTES + 1), file(5, "application/pdf"), file(0), ...Array.from({ length: 11 }, () => file(MAX_PICTURE_BYTES))],
    });
    const shared = (await lastShared())!;
    expect([shared.title.length, shared.text.length, shared.cut]).toEqual([10_000, 10_000, true]);
    expect([shared.pictures, shared.left_out]).toEqual([10, 4]);
    // The empty place of a form without a file is no file.
    await share({ text: "x", pictures: [file(0, "application/octet-stream", "")] });
    expect(await lastShared()).toMatchObject({ cut: false, pictures: 0, left_out: 0 });
  });

  it("asks for another try when it could not be read or kept", async () => {
    expect(await share(null)).toEqual(AGAIN);
    full = true;
    expect(await share({ text: "x" })).toEqual(AGAIN);
    full = false;
    expect(await share({ text: "x" })).toEqual(TAKEN);
  });
});

it("takes over from an older one right away, and stays away from the login", () => {
  on.install!({});
  expect(skipWaiting).toHaveBeenCalledOnce();
  expect(Object.keys(on).sort()).toEqual(["fetch", "install", "notificationclick", "push"]);
  expect(CODE.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, "")).not.toMatch(/localStorage|indexedDB|api\/|\bfetch\(/);
});
