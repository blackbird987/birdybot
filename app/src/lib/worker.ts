/*
 * What the worker of the app (public/worker.js) leaves behind for the page: which
 * notifications arrived, and what another app shared. In the browser's cache,
 * but only as a place to keep things, under addresses that nothing is served at.
 */

import { shellOf } from "./shell";

/** Without https there is none, and the installed apps have no notifications of their own yet. */
export const mayHaveWorker = () => window.isSecureContext && "serviceWorker" in navigator && !shellOf(navigator.userAgent);

const STORE = "own-app-worker";
const kept = (name: string) => new URL(`worker/${name}`, document.baseURI).href;

async function read(name: string): Promise<Response | null> {
  try {
    return (await caches.match(kept(name), { cacheName: STORE })) ?? null;
  } catch {
    // Not on this address, or this browser keeps nothing.
    return null;
  }
}

export interface Arrival {
  id: string;
  /** Unix seconds, by the clock of this device. */
  at: number;
  /** Whether the browser took it to show. The phone can hide it all the same. */
  shown: boolean;
}

export const arrivalOf = async (id: string): Promise<Arrival | null> =>
  ((await (await read(`arrived/${id}`))?.json()) as Arrival | undefined) ?? null;

/** The last thing another app shared. Anybody can have written what is in it. */
export interface Shared {
  id: string;
  at: number;
  title: string;
  text: string;
  url: string;
  /** Some of the text was too long. */
  cut: boolean;
  pictures: number;
  /** How many files were too many, too large or no picture. */
  left_out: number;
}

export const lastShared = async (): Promise<Shared | null> =>
  ((await (await read("shared"))?.json()) as Shared | undefined) ?? null;

export const sharedPicture = async (id: string, at: number): Promise<Blob | null> =>
  (await (await read(`shared/${id}/${at}`))?.blob()) ?? null;

export async function dropShared(): Promise<void> {
  const store = await caches.open(STORE);
  const all = (await store.keys()).filter(({ url }) => url === kept("shared") || url.startsWith(kept("shared/")));
  await Promise.all(all.map((one) => store.delete(one)));
}

/** Everything the worker kept. */
export async function dropKept(): Promise<void> {
  if (typeof caches !== "undefined") await caches.delete(STORE);
}
