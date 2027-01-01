import { addTransitionType, createContext, startTransition, useEffect, useState } from "react";

/** Which sample the home screen shows. Real data has only one home. */
export type Sample = "busy" | "empty";

/** The two sides of home, on a phone. The list of sessions is next to the page on a computer. */
export type HomeView = "inbox" | "projects";

/** The two sides of a project: what is worked on, and what it puts out. */
export type Tab = "sessions" | "live";

/** One row on a Live page, by the name of its card and its own id. */
export interface RowPlace {
  card: string;
  row: string;
}

/**
 * A picture in a thread: the event that brought it, and its place in that event.
 * One from before the log has no event, and there it is the id of its message.
 */
export interface PicturePlace {
  event: number | string;
  at: number;
}

/** Something that was said in a thread: its event, or the id of its message when it is from before the log. */
export type Place = number | string;

export type Route =
  | { page: "home"; sample: Sample; view: HomeView }
  | { page: "repo"; name: string; tab: Tab }
  | ({ page: "row"; name: string } & RowPlace)
  /** Starts a session about a project's Live page, or about one row of it. */
  | { page: "ask"; name: string; about: RowPlace | null }
  /** Starts a session in a project, about whatever you say. */
  | { page: "new"; name: string }
  /**
   * `at`: opened at something that was said, and not at its newest. And what is open on
   * top of it: the sheet with its `family`, or one of its pictures.
   */
  | { page: "thread"; id: string; at: Place | null; family: boolean; picture: PicturePlace | null }
  /** Who is let in, and how to add one more. */
  | { page: "devices" }
  /** The Claude accounts of the bot, and signing in to one again. */
  | { page: "accounts" }
  /** What is set for the whole bot. */
  | { page: "settings" }
  /** Has the bot do something by the clock. */
  | { page: "schedule" }
  /** Makes a project of a folder, or a new one. */
  | { page: "add" }
  /** Finds what was said. What somebody looks for is never in the address. */
  | { page: "search"; project: string | null }
  /** What another app shared with this one. `again`: it came before the app could take it. */
  | { page: "share"; again: boolean }
  /** Connects this device. Its code is not in here, see `takeAddress`. */
  | { page: "pair" }
  | { page: "unknown" };

/** Addresses used to start with one of these, and may still be bookmarked. */
const OLD_LOOKS = ["conversation", "dashboard", "dense"];

function decode(part: string): string | null {
  try {
    return decodeURIComponent(part);
  } catch {
    return null;
  }
}

/** What comes after the name of a project. */
function repoRoute(name: string, rest: readonly string[], params: URLSearchParams): Route | null {
  const [side, card, row, ...more] = rest;
  if (side === undefined) return { page: "repo", name, tab: "sessions" };
  if (side === "ask" && card === undefined) {
    const about = { card: params.get("card"), row: params.get("row") };
    return { page: "ask", name, about: about.card && about.row ? { card: about.card, row: about.row } : null };
  }
  if (side === "new" && card === undefined) return { page: "new", name };
  if (side !== "live" || more.length > 0) return null;
  if (card === undefined) return { page: "repo", name, tab: "live" };
  return row === undefined ? null : { page: "row", name, card, row };
}

function pictureIn(params: URLSearchParams): PicturePlace | null {
  const [, event, old, at] = /^(?:(\d{1,15})|old-(\d{1,20}))\.(\d{1,3})$/.exec(params.get("picture") ?? "") ?? [];
  const from = old ?? (event && Number(event));
  return from && at !== undefined ? { event: from, at: Number(at) } : null;
}

function placeIn(params: URLSearchParams): Place | null {
  const [, event, old] = /^(?:([1-9]\d{0,14})|old-(\d{1,20}))$/.exec(params.get("at") ?? "") ?? [];
  return old ?? (event === undefined ? null : Number(event));
}

/** Hash routes, so any static file server on any path will do. */
export function parseRoute(hash: string): Route {
  const [path = "", query = ""] = hash.replace(/^#/, "").split("?");
  const params = new URLSearchParams(query);
  // Split first and decode after, so a name with a slash in it stays whole.
  let parts = path.split("/").filter(Boolean);
  if (OLD_LOOKS.includes(parts[0] ?? "") && (parts[1] === "home" || parts[1] === "thread")) {
    parts = parts.slice(parts[1] === "home" ? 2 : 1);
  }
  const [page, arg, ...rest] = parts;
  if (page === undefined) {
    return {
      page: "home",
      sample: params.get("sample") === "empty" ? "empty" : "busy",
      view: params.get("view") === "projects" ? "projects" : "inbox",
    };
  }
  if (page === "pair") return { page: "pair" };
  if (page === "devices" && arg === undefined) return { page: "devices" };
  if (page === "accounts" && arg === undefined) return { page: "accounts" };
  if (page === "settings" && arg === undefined) return { page: "settings" };
  if (page === "settings" && arg === "schedule" && rest.length === 0) return { page: "schedule" };
  if (page === "add" && arg === undefined) return { page: "add" };
  if (page === "search" && arg === undefined) return { page: "search", project: params.get("project") || null };
  if (page === "share" && rest.length === 0 && (arg === undefined || arg === "again")) return { page: "share", again: arg === "again" };
  if (arg !== undefined && rest.length === 0 && page === "thread" && /^\d+$/.test(arg)) {
    return { page: "thread", id: arg, at: placeIn(params), family: params.has("family"), picture: pictureIn(params) };
  }
  if (arg !== undefined && page === "repo") {
    const [name, ...inside] = [arg, ...rest].map(decode);
    const whole = inside.every((part) => part !== null);
    return (name && whole && repoRoute(name, inside, params)) || { page: "unknown" };
  }
  return { page: "unknown" };
}

export const homeHref = (sample: Sample = "busy"): string => (sample === "empty" ? "#/?sample=empty" : "#/");
export const projectsHref = (sample: Sample = "busy"): string => `#/?view=projects${sample === "empty" ? "&sample=empty" : ""}`;
export const repoHref = (name: string): string => `#/repo/${encodeURIComponent(name)}`;
export const liveHref = (name: string): string => `${repoHref(name)}/live`;
export const rowHref = (name: string, { card, row }: RowPlace): string =>
  `${liveHref(name)}/${encodeURIComponent(card)}/${encodeURIComponent(row)}`;
export const askHref = (name: string, about: RowPlace | null = null): string =>
  `${repoHref(name)}/ask${about ? `?${new URLSearchParams({ card: about.card, row: about.row })}` : ""}`;
export const newHref = (name: string): string => `${repoHref(name)}/new`;
const placeText = (place: Place): string => (typeof place === "string" ? `old-${place}` : `${place}`);
export const threadHref = (id: string, at: Place | null = null): string => `#/thread/${id}${at === null ? "" : `?at=${placeText(at)}`}`;
/** On top of the thread, at the same place in it. */
const onThread = (id: string, at: Place | null, what: string): string => `${threadHref(id, at)}${at === null ? "?" : "&"}${what}`;
/** The place the thread on this page was opened at, so that what opens on top of it can keep it. */
export const PlaceContext = createContext<Place | null>(null);
/** The page of what a message goes to, see `Outbox`: the id of a thread, or the address of a screen that starts one. */
export const placeHref = (to: string): string => (to.startsWith("#") ? to : threadHref(to));
export const familyHref = (id: string, at: Place | null = null): string => onThread(id, at, "family");
export const pictureHref = (id: string, { event, at: nth }: PicturePlace, at: Place | null = null): string =>
  onThread(id, at, `picture=${placeText(event)}.${nth}`);
export const devicesHref = (): string => "#/devices";
export const accountsHref = (): string => "#/accounts";
export const settingsHref = (): string => "#/settings";
export const newScheduleHref = (): string => "#/settings/schedule";
export const addHref = (): string => "#/add";
export const searchHref = (project: string | null = null): string =>
  project === null ? "#/search" : `#/search?project=${encodeURIComponent(project)}`;
export const shareHref = (again = false): string => (again ? "#/share/again" : "#/share");
export const pairHref = (): string => "#/pair";

/** One address per page, whatever is open on top of it. Null where there is no page. */
export function pageAddress(route: Route): string | null {
  switch (route.page) {
    // Both views, and both tabs of a project: they have the same header, and only what is under it changes.
    case "home":
      return homeHref(route.sample);
    case "repo":
      return repoHref(route.name);
    case "row":
      return rowHref(route.name, route);
    case "ask":
      return askHref(route.name, route.about);
    case "new":
      return newHref(route.name);
    case "thread":
      return threadHref(route.id, route.at);
    case "devices":
      return devicesHref();
    case "accounts":
      return accountsHref();
    case "settings":
      return settingsHref();
    case "schedule":
      return newScheduleHref();
    case "add":
      return addHref();
    // With and without a project: it is the same search, in more or in less.
    case "search":
      return searchHref();
    case "share":
      return shareHref(route.again);
    case "pair":
      return pairHref();
    case "unknown":
      return null;
  }
}

/** How a page change is drawn. `replace` is a change without a direction. */
export type Direction = "forward" | "back" | "replace";

/**
 * What this app writes on every entry it adds to the browser's history: its
 * place in it and the address before it. That tells back from forward, and
 * whether going back stays inside the app.
 */
interface Entry {
  at: number;
  from: string | null;
  /** Not another page: something that is on at this one, and that Back ends. See `addStep`. */
  step?: true;
  /** What the browser calls the entry under a step. Not in a browser without `navigation`. */
  under?: string;
}
const entry = (): Entry | null => {
  const state = history.state as Partial<Entry> | null;
  if (typeof state?.at !== "number") return null;
  return { at: state.at, from: state.from ?? null, ...(state.step && { step: true, under: state.under }) };
};
/** Older browsers don't have it. */
const navigation = (): Navigation | undefined => (window as { navigation?: Navigation }).navigation;

/** Where we were before the change that is coming in. */
let here = { at: 0, hash: "" };
/** How the next change is drawn, when its place in the history does not say. */
let drawAs: Direction | null = null;

/** Goes to another address without leaving the current one behind. */
export function replaceAddress(href: string, direction: Direction = "replace"): void {
  const now = entry();
  history.replaceState(now && { at: now.at, from: now.from }, "", href);
  drawAs = direction;
  window.dispatchEvent(new Event("hashchange"));
}

/** Back where there is something of ours to go back to, otherwise up to `fallback`. */
export function goBack(fallback: string): void {
  const now = entry();
  if (now?.step) {
    // Out of what is on first, and then from the page itself.
    window.addEventListener("popstate", () => goBack(fallback), { once: true });
    endStep(now);
  } else if ((now?.at ?? 0) > 0) history.back();
  else replaceAddress(fallback, "back");
}

/** Closes something that is open on top of `href`. */
export function closeTo(href: string): void {
  if (entry()?.from === href) history.back();
  else replaceAddress(href);
}

/** For something on this page that Back should end, without another address: that is a `popstate` and no `hashchange`. */
export function addStep(): void {
  // One is enough: whatever is on ends together.
  if (entry()?.step) return;
  here = { at: here.at + 1, hash: window.location.hash };
  const under = navigation()?.currentEntry?.key;
  history.pushState({ at: here.at, from: here.hash || homeHref(), step: true, ...(under && { under }) } satisfies Entry, "");
}

/**
 * Back to under a step. Not always one back: a frame on this page writes in the same
 * history, and one that a session made can fill it. A browser without `navigation`
 * forgets what a frame wrote as soon as that is gone, so then it is one.
 */
function endStep({ under }: Entry): void {
  const all = navigation();
  if (!under || !all) return history.back();
  // So full that the browser dropped what was under it. Then this is that page from now on,
  // and there is nothing of ours before it.
  if (!all.entries().some(({ key }) => key === under)) {
    here.at = 0;
    history.replaceState({ at: 0, from: null } satisfies Entry, "");
    window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
    return;
  }
  const { committed, finished } = all.traverseTo(under);
  // Another one came in between, and that one counts.
  for (const going of [committed, finished]) going?.catch(() => {});
}

/** It ended some other way, so Back has nothing left to do here. */
export function dropStep(): void {
  const now = entry();
  if (now?.step) endStep(now);
}

/** Notes where in the history we are now, and how we got here. */
function arrive(): Direction {
  const before = here;
  const known = entry();
  const at = known?.at ?? before.at + 1;
  // A link leaves an entry without our mark, that is how a new one shows.
  if (!known) history.replaceState({ at, from: before.hash || homeHref() } satisfies Entry, "");
  here = { at, hash: window.location.hash };
  const direction = drawAs ?? (at === before.at ? "replace" : at > before.at ? "forward" : "back");
  drawAs = null;
  // Back on a page where something was on when you left it. It is not on any more.
  if (known?.step && direction === "back") endStep(known);
  return direction;
}

export interface Address {
  hash: string;
  /** From the link that led here, when that was one to connect a device. */
  code: string;
}

let code = "";

/**
 * Reads the address, and takes the code of a pairing link out of it. That
 * comes before anything else sees the address, so the code is not in the
 * history, not in what this app writes there, and not there at the first request.
 */
function takeAddress(): Address {
  const found = /^#\/pair\/([^/?]+)/.exec(window.location.hash)?.[1];
  if (found !== undefined) {
    code = decode(found) ?? "";
    history.replaceState(history.state, "", pairHref());
  } else if (window.location.hash !== pairHref()) {
    code = "";
  }
  return { hash: window.location.hash, code };
}

/**
 * The address as the screens see it. A change is a React transition, that is
 * what makes `<ViewTransition>` animate it. It listens to `hashchange` and not
 * to `popstate`: React draws inside a `popstate` at once, without animation.
 */
export function useAddress(): Address {
  const [address, setAddress] = useState(takeAddress);
  useEffect(() => {
    if (!entry()) history.replaceState({ at: 0, from: null } satisfies Entry, "");
    here = { at: entry()?.at ?? 0, hash: window.location.hash };
    // The page was loaded again while something was on.
    dropStep();
    // A swipe back is drawn by the browser itself. A second animation on top
    // of that would show the page change twice.
    let drawn = false;
    const onPop = (event: PopStateEvent) => {
      drawn = event.hasUAVisualTransition ?? false;
      // The end of a step. The address is the same, so nothing else is going to say so.
      if (window.location.hash === here.hash) {
        here.at = entry()?.at ?? here.at;
        drawn = false;
      }
    };
    const onChange = () => {
      const next = takeAddress();
      const direction = arrive();
      const update = () => setAddress(next);
      if (drawn) update();
      else {
        startTransition(() => {
          addTransitionType(direction);
          update();
        });
      }
      drawn = false;
    };
    window.addEventListener("popstate", onPop);
    window.addEventListener("hashchange", onChange);
    return () => {
      window.removeEventListener("popstate", onPop);
      window.removeEventListener("hashchange", onChange);
    };
  }, []);
  return address;
}
