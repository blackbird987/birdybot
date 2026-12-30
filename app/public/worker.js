/*
 * Runs in the browser next to the pages of the app, also when none is open.
 * It handles three things: a ping, a tap on one, and what another app shares
 * with this one. It never answers for a page or a file of the app, so it can't
 * show an old version of either, and it never touches the login or `api/`.
 *
 * It is sent as it is, without the build. What it keeps for the page is read by
 * src/lib/worker.ts, and src/worker.test.ts holds the two together. The page takes
 * notifications away too, in src/lib/shown.ts.
 */

/** Used to keep a few things and never to answer a request. */
const STORE = "own-app-worker";
/** One entry per test: `arrived/<id>`. */
const ARRIVED = "arrived/";
/** The list, and next to it `shared/<id>/<number>` for each picture. */
const SHARED = "shared";

const MAX_ARRIVED = 10;
const MAX_CHARS = 10_000;
/* The same as in src/lib/pictures.ts. */
const MAX_PICTURES = 10;
const MAX_PICTURE_BYTES = 8_000_000;

const here = (path) => new URL(path, self.registration.scope).href;
/** Made-up addresses. Nothing is served there. */
const kept = (name) => here(`worker/${name}`);
const openPages = () => self.clients.matchAll({ type: "window", includeUncontrolled: true });

// An installed app is never really closed, so an old worker would stay for good.
self.addEventListener("install", () => self.skipWaiting());

// --- A ping ---

function read(data) {
  try {
    const said = data.json();
    return typeof said === "object" && said !== null ? said : {};
  } catch {
    return {};
  }
}
const words = (value, otherwise) => (typeof value === "string" && value !== "" ? value : otherwise);

async function noteArrival(id, shown) {
  const store = await caches.open(STORE);
  await store.put(kept(ARRIVED + id), Response.json({ id, at: Date.now() / 1000, shown }));
  const all = (await store.keys()).filter(({ url }) => url.startsWith(kept(ARRIVED)));
  for (const old of all.slice(0, -MAX_ARRIVED)) await store.delete(old);
}

/**
 * The tag of the one that says how many there are. Any other tag is a place in the Inbox.
 * Also in src/lib/shown.ts and in bot/app_server/pings.py.
 */
const COUNT = "inbox";

async function showing(which) {
  try {
    return await self.registration.getNotifications(which);
  } catch {
    // Then nothing is taken away.
    return [];
  }
}

/**
 * About something in the Inbox. A newer one replaces the one with its tag, and what
 * is no longer in the Inbox goes. src/lib/shown.ts does that too, with the app open.
 */
async function showNews({ title, body, to, tag, sound, at, open, places }) {
  const when = typeof at === "number" ? at : 0;
  // Pings can overtake each other. The older one then only says the newer one again.
  const later = (await showing({ tag })).find(({ data }) => data?.at > when);
  await self.registration.showNotification(later ? later.title : words(title, "Own app"), {
    body: later ? later.body : words(body, "Something is new."),
    icon: here("icon-192.png"),
    tag,
    ...(sound === false || later ? { silent: true } : { renotify: true }),
    data: later ? later.data : { to: words(to, "#/"), at: when, places: Array.isArray(places) ? places : null },
  });
  if (!Array.isArray(open)) return;
  for (const one of await showing()) {
    if (one.tag === tag || !(one.data?.at < when)) continue;
    const about = one.tag === COUNT ? one.data.places : [one.tag];
    if (about && !about.some((place) => open.includes(place))) one.close();
  }
}

async function show(data) {
  // A browser wants one shown for every ping, also for one that can't be read.
  const said = read(data);
  const { id, title, body, to, tag } = said;
  if (typeof tag === "string" && tag !== "") return showNews(said);
  let shown = true;
  try {
    await self.registration.showNotification(words(title, "Own app"), {
      body: words(body, "Something is new."),
      icon: here("icon-192.png"),
      data: { to: words(to, "#/") },
    });
  } catch {
    shown = false;
  }
  if (typeof id !== "string" || !/^[\w-]{1,64}$/.test(id)) return;
  try {
    await noteArrival(id, shown);
  } finally {
    for (const page of await openPages()) page.postMessage({ kind: "arrived", id });
  }
}
self.addEventListener("push", (event) => event.waitUntil(show(event.data)));

/** Only ever to a page of this app, whatever the ping says. */
async function open(to) {
  const place = typeof to === "string" && to.startsWith("#/") ? to : "#/";
  for (const page of await openPages()) {
    if (!page.url.startsWith(self.registration.scope)) continue;
    try {
      await page.focus();
      page.postMessage({ kind: "open", to: place });
      return;
    } catch {
      // It was just closed, or this browser doesn't let it come to the front.
    }
  }
  await self.clients.openWindow(here(place));
}
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(open(event.notification.data?.to));
});

// --- What another app shares ---

/*
 * Any website can make a browser send something to this address, and that looks
 * the same as the share menu. So it is only kept, up to a limit, and the page
 * shows it as plain text and does nothing with it by itself.
 */
async function keepShared(request) {
  const form = await request.formData();
  let cut = false;
  const text = (name) => {
    const value = form.get(name);
    if (typeof value !== "string") return "";
    if (value.length > MAX_CHARS) cut = true;
    return value.slice(0, MAX_CHARS);
  };
  const said = { title: text("title"), text: text("text"), url: text("url") };
  const files = form.getAll("pictures").filter((file) => typeof file !== "string" && (file.size > 0 || file.name !== ""));
  const good = files.filter(({ type, size }) => type.startsWith("image/") && size > 0 && size <= MAX_PICTURE_BYTES);
  const pictures = good.slice(0, MAX_PICTURES);

  // The list last, so it never names a picture that is not there.
  const store = await caches.open(STORE);
  const id = crypto.randomUUID();
  const before = (await store.keys()).filter(({ url }) => url.startsWith(kept(`${SHARED}/`)));
  for (const [at, picture] of pictures.entries()) {
    await store.put(kept(`${SHARED}/${id}/${at}`), new Response(picture, { headers: { "Content-Type": picture.type } }));
  }
  const list = { id, at: Date.now() / 1000, ...said, cut, pictures: pictures.length, left_out: files.length - pictures.length };
  await store.put(kept(SHARED), Response.json(list));
  for (const old of before) await store.delete(old);
}

/** One after the other, or the first could remove the pictures of the second. */
let last = Promise.resolve();

async function takeShared(request) {
  const mine = last.then(() => keepShared(request));
  last = mine.catch(() => {});
  try {
    await mine;
    return Response.redirect(here("#/share"), 303);
  } catch {
    return Response.redirect(here("#/share/again"), 303);
  }
}
self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method === "POST" && request.url === here("share")) event.respondWith(takeShared(request));
});
