/** The installed app this page runs in, when it does. */
export interface Shell {
  on: "android" | "linux";
  version: string;
}

/** Both apps say who they are at the end of the browser's own name, see `shells/`. */
export function shellOf(agent: string): Shell | null {
  const version = / OwnApp\/(\d+(?:\.\d+)*)(?: |$)/.exec(agent)?.[1];
  return version === undefined ? null : { on: /Android/.test(agent) ? "android" : "linux", version };
}

/** Whether `one` is a later version than `other`. Both are numbers with dots between them. */
export function isNewer(one: string, other: string): boolean {
  const [a, b] = [one, other].map((version) => version.split(".").map((part) => Number.parseInt(part, 10) || 0));
  for (let i = 0; i < Math.max(a!.length, b!.length); i++) {
    const [x, y] = [a![i] ?? 0, b![i] ?? 0];
    if (x !== y) return x > y;
  }
  return false;
}

/** What the Android app is called on the phone, see `applicationId` in shells/android. */
const PACKAGE = "app.own.shell";

/**
 * Opens the installed Android app with this address and a code. Without the app
 * the browser goes to `page` instead. A link and not a button: a browser only
 * follows these after a tap.
 */
export function openInApp(origin: string, code: string, page: string): string {
  const to = `address=${encodeURIComponent(origin)}&code=${encodeURIComponent(code)}`;
  return `intent://pair?${to}#Intent;scheme=ownapp;package=${PACKAGE};S.browser_fallback_url=${encodeURIComponent(page)};end`;
}
