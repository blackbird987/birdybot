import { use, useEffect } from "react";
import type { HomeResponse } from "../../contract";
import type { Loaded, ThreadView } from "./data";
import { LoginContext } from "./login";
import { mayHaveWorker } from "./worker";

/*
 * Takes away notifications of what was dealt with. The worker does the same with each
 * new one (public/worker.js), and what they have in common is that `tag` is a place
 * in the Inbox and `data` what is below. One without that is a test, and stays.
 */

/** The tag of the one that says how many there are, as in public/worker.js. */
const COUNT = "inbox";

interface About {
  /** Unix seconds by the clock of the bot: when it looked. */
  at?: number;
  /** Of the one with how many: what it was about, if that fitted. */
  places?: string[] | null;
}

async function takeAway(isOver: (tag: string, about: About) => boolean): Promise<void> {
  if (!mayHaveWorker()) return;
  try {
    const worker = await navigator.serviceWorker.getRegistration(document.baseURI);
    for (const one of (await worker?.getNotifications()) ?? []) {
      if (isOver(one.tag, (one.data ?? {}) as About)) one.close();
    }
  } catch {
    // They stay until the next one comes in.
  }
}

/** For when nobody is logged in here any more. */
export const takeAllAway = (): Promise<void> => takeAway(() => true);

/** What `home` no longer has in the Inbox. `inbox`: the Inbox itself is on the screen, so how many there are is too. */
export function useDealtWith(home: Loaded<HomeResponse>, inbox: boolean): void {
  const own = use(LoginContext) !== null;
  useEffect(() => {
    // What the page still had from before, or could not ask again, says nothing about now.
    if (!own || home.state !== "ready" || !home.fresh || home.outdated) return;
    const { generated_at: now, inbox_places: open } = home.value as Partial<HomeResponse>;
    const looksAtIt = inbox && !document.hidden;
    void takeAway((tag, { at, places }) => {
      if (tag === "" || at === undefined || at >= now!) return false;
      if (tag === COUNT && looksAtIt) return true;
      const about = tag === COUNT ? places : [tag];
      return !!open && !!about && !about.some((place) => open.includes(place));
    });
  }, [own, home, inbox]);
}

/** The session that is open on this device. */
export function useSeen(id: string, thread: Loaded<ThreadView | null>): void {
  const own = use(LoginContext) !== null;
  useEffect(() => {
    if (!own || thread.state !== "ready" || !thread.fresh || thread.outdated || document.hidden) return;
    void takeAway((tag) => tag === id);
  }, [own, id, thread]);
}
