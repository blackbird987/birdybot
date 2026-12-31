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
interface Options { body: string; tag?: string; renotify?: boolean; silent?: boolean; data: { to: string } }
let shown: { title: string; options: Options }[];
/** What is on the screen of the device now, by its title. */
let screen: Map<string, { title: string; options: Options }>;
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
  screen = new Map();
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
        if (options.renotify && !options.tag) throw new TypeError("renotify without a tag");
        if (options.renotify && options.silent) throw new TypeError("renotify and silent");
        shown.push({ title, options });
        screen.set(options.tag ?? `no tag ${shown.length}`, { title, options });
      },
      getNotifications: async (which?: { tag?: string }) =>
        [...screen]
          .filter(([, { options }]) => which?.tag === undefined || options.tag === which.tag)
          .map(([key, { title, options }]) => ({
            title, body: options.body, tag: options.tag ?? "", data: options.data, close: () => void screen.delete(key),
          })),
    },
    clients: { matchAll: async () => pages, openWindow: async (url: string) => void opened.push(url) },
  };
  // The Response of Node can't read a file of jsdom, or lead to an address like these.
  const answers = {
    json: (value: unknown) => new Response(JSON.stringify(value)),
    redirect: (url: string, status: number) => ({ url, status }),
  };
  const Answer = Object.assign(function (body: File | string, init: ResponseInit) {
    return new Response(typeof body === "string" ? body : body.name, init);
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

describe("a ping about the Inbox", () => {
  const A = "900000000000000001";
  const B = "900000000000000002";
  const news = (tag: string, at: number, open?: string[], more: object = {}) =>
    ping({ v: 1, id: `${tag}-${at}`, title: `${tag} at ${at}`, body: "Line", to: `#/thread/${tag}`, tag, sound: true, at, open, ...more });
  const onScreen = () => [...screen.values()].map(({ title }) => title).sort();

  it("replaces the one about the same session, with sound only when it says so", async () => {
    await news(A, 100, [A]);
    await news(A, 200, [A], { sound: false });
    expect(onScreen()).toEqual([`${A} at 200`]);
    expect(shown.map(({ options: { tag, renotify, silent } }) => [tag, renotify, silent])).toEqual([
      [A, true, undefined], [A, undefined, true],
    ]);
  });

  it("does not take the place of a newer one when it comes late", async () => {
    await news(A, 200, [A]);
    await news(B, 210, [A, B]);
    await news(A, 100, []);
    expect(onScreen()).toEqual([`${A} at 200`, `${B} at 210`]);
    expect(shown[2]).toMatchObject({ title: `${A} at 200`, options: { silent: true, data: { to: `#/thread/${A}`, at: 200 } } });
  });

  it("takes away what is no longer in the Inbox, and nothing else", async () => {
    await ping({ id: "test", title: "A test" });
    await news(A, 100, [A]);
    await news(B, 110, [A, B]);
    await news("notice", 120, [B, "notice"]);
    expect(onScreen()).toEqual(["A test", `${B} at 110`, "notice at 120"].sort());
    // Without the list it knows nothing about the others.
    await news(A, 130);
    expect(onScreen()).toHaveLength(4);
  });

  it("keeps how many there are for as long as one of them is there", async () => {
    await news("inbox", 100, [A, B], { places: [A, B] });
    await news("notice", 110, [B, "notice"]);
    expect(onScreen()).toEqual(["inbox at 100", "notice at 110"]);
    await news("notice", 120, ["notice"]);
    expect(onScreen()).toEqual(["notice at 120"]);
    await news("inbox", 130, [A, "notice"]);
    await news("notice", 140, ["notice"]);
    expect(onScreen()).toEqual(["inbox at 130", "notice at 140"]);
  });

  it("is not noted down, so a test is not pushed out", async () => {
    pages = [page()];
    await ping({ id: "test" });
    for (let n = 0; n < 13; n++) await news(A, 100 + n, [A]);
    expect(names()).toEqual(["worker/arrived/test"]);
    expect(said).toEqual([{ kind: "arrived", id: "test" }]);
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
  it("is the only thing it answers, next to opening the app", () => {
    const respondWith = vi.fn();
    for (const [method, url, mode] of [
      ["GET", SCOPE], ["GET", `${SCOPE}index.html`], ["GET", `${SCOPE}assets/index-abc.js`], ["GET", `${SCOPE}share`],
      ["GET", `${SCOPE}api/v1/home`], ["POST", `${SCOPE}api/v1/push/test`], ["POST", SCOPE], ["POST", `${SCOPE}share/`],
      ["POST", `${SCOPE}share?a=1`], ["POST", "https://example.org/share"], ["PUT", `${SCOPE}share`],
      ["GET", SCOPE, "cors"], ["GET", SCOPE, "same-origin"], ["POST", SCOPE, "navigate"], ["GET", `${SCOPE}api/v1/home`, "navigate"],
      ["GET", `${SCOPE}assets/index-abc.js`, "navigate"], ["GET", `${SCOPE}worker.js`, "navigate"], ["GET", "https://example.org/", "navigate"],
    ]) on.fetch!({ request: { method, url, mode }, respondWith });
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

describe("opening the app", () => {
  const open = async (server: () => Promise<Response>, url = `${SCOPE}#/thread/90000000`) => {
    const asked = vi.fn(server);
    vi.stubGlobal("fetch", asked);
    const request = { method: "GET", mode: "navigate", url };
    const answers: Promise<Response>[] = [];
    on.fetch!({ request, respondWith: (one: Promise<Response>) => answers.push(one) });
    expect(asked.mock.calls).toEqual([[request]]);
    return answers[0]!;
  };
  /** Everything of the server has it, see `HEADERS` in bot/app_server/web.py. */
  const headers = { "Referrer-Policy": "no-referrer" };
  const title = async (answer: Response) => new DOMParser().parseFromString(await answer.text(), "text/html").title;

  it("hands on every answer of the server as it came, an error too", async () => {
    for (const status of [200, 404, 421, 500, 502, 503]) {
      const real = new Response("the app", { status, headers });
      expect(await open(async () => real)).toBe(real);
    }
    // Somebody else in between, and not that one 502.
    const other = new Response("", { status: 403 });
    expect(await open(async () => other)).toBe(other);
  });

  it("says that the PC can't be reached when nothing answers", async () => {
    const answer = await open(() => Promise.reject(new TypeError("Failed to fetch")));
    expect([answer.status, answer.headers.get("Cache-Control")]).toEqual([503, "no-store"]);
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    expect([page.documentElement.lang, page.querySelectorAll("h1").length, page.querySelectorAll("button").length]).toEqual(["en", 1, 1]);
    expect(page.querySelector("h1")!.textContent).toBe("The PC can\u2019t be reached");
    // Tailscale first, and that it does not know.
    expect(page.querySelector("main")!.textContent).toMatch(/Tailscale is off[^]*PC with the bot is off[^]*can\u2019t tell which/);
    // There is nobody to get anything else from.
    expect(page.querySelector("[src], [href], img, link")).toBeNull();
    const csp = answer.headers.get("Content-Security-Policy")!;
    for (const tag of ["style", "script"]) {
      const sum = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(page.querySelector(tag)!.textContent));
      expect(csp).toContain(`${tag}-src 'sha256-${btoa(String.fromCharCode(...new Uint8Array(sum)))}'`);
    }
    expect(csp).toContain("default-src 'none'; connect-src 'self'");
  });

  it("answers a tap also while it is asking by itself", async () => {
    const answer = await open(() => Promise.reject(new TypeError("Failed to fetch")));
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    // A page that was only parsed counts as hidden, and a hidden one does not ask.
    Object.defineProperty(page, "hidden", { value: false });
    vi.useFakeTimers();
    try {
      let fail = () => {};
      const asked = vi.fn(() => new Promise((_, no) => (fail = () => no(new TypeError("Failed to fetch")))));
      const reload = vi.fn();
      new Function("document", "location", "fetch", "addEventListener", page.querySelector("script")!.textContent!)(
        page, { pathname: "/", reload }, asked, () => {},
      );
      const status = page.querySelector("[role=status]")!;
      const before = status.textContent;
      await vi.advanceTimersByTimeAsync(4_000);
      expect([asked.mock.calls.length, status.textContent]).toEqual([1, before]);
      page.querySelector("button")!.click();
      expect([asked.mock.calls.length, status.textContent]).toEqual([1, "Trying"]);
      fail();
      await vi.advanceTimersByTimeAsync(0);
      expect(status.textContent).toBe("Still no answer. This page keeps trying.");
      // And by itself once more, until there is one.
      asked.mockImplementation(async () => new Response("the app"));
      await vi.advanceTimersByTimeAsync(4_000);
      expect([asked.mock.calls.length, reload.mock.calls.length]).toEqual([2, 1]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not wait for ever", async () => {
    vi.useFakeTimers();
    try {
      const answer = open(() => new Promise(() => {}));
      await vi.advanceTimersByTimeAsync(12_000);
      vi.useRealTimers();
      expect(await title(await answer)).toBe("The PC can\u2019t be reached");
    } finally {
      vi.useRealTimers();
    }
  });

  it("tells a PC without the bot apart, and does not claim to know why", async () => {
    const answer = await open(async () => new Response("", { status: 502 }));
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    expect(page.title).toBe("The bot isn\u2019t answering right now");
    expect(page.querySelector("main")!.textContent).toContain("The bot may be starting");
  });

  it("keeps nothing of it", async () => {
    await open(async () => new Response("the app", { headers }));
    await open(() => Promise.reject(new TypeError("Failed to fetch")));
    expect(names()).toEqual([]);
  });
});

it("takes over from an older one right away, and stays away from the login", () => {
  on.install!({});
  expect(skipWaiting).toHaveBeenCalledOnce();
  expect(Object.keys(on).sort()).toEqual(["fetch", "install", "notificationclick", "push"]);
  const code = CODE.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, "");
  expect(code).not.toMatch(/localStorage|indexedDB|api\//);
  // Opening the app, as it was asked, and its own page that looks whether there is an answer again.
  expect(code.match(/\bfetch\(\w*/g)).toEqual(["fetch(location", "fetch(request"]);
});
