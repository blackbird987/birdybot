import { createContext, useEffect, useState } from "react";

/** Asking more often than this tells nothing new. */
const EVERY = 10 * 60_000;
const TIMEOUT = 15_000;

/** The file with all of the app's code. Its name changes with what is in it. */
const scriptOf = (page: Document): string | null =>
  page.querySelector('script[type="module"][src]')?.getAttribute("src") ?? null;

/** Whether the bot now gives out another app than the one that is running here. */
async function isReplaced(): Promise<boolean> {
  const response = await fetch(new URL("index.html", document.baseURI), {
    cache: "no-store",
    credentials: "omit",
    signal: AbortSignal.timeout(TIMEOUT),
  });
  if (!response.ok) return false;
  const [running, newest] = [scriptOf(document), scriptOf(new DOMParser().parseFromString(await response.text(), "text/html"))];
  return running !== null && newest !== null && newest !== running;
}

/**
 * Looks for a newer app when this one comes back to the front. An installed app
 * is never closed, so without this it would stay as old as it is. It only tells.
 */
export function useNewVersion(on: boolean): boolean {
  const [newer, setNewer] = useState(false);
  useEffect(() => {
    if (!on || newer) return;
    let gone = false;
    let asked = Date.now();
    const onFront = () => {
      if (document.hidden || Date.now() - asked < EVERY) return;
      asked = Date.now();
      isReplaced().then(
        (yes) => {
          if (yes && !gone) setNewer(true);
        },
        // No bot to ask. The next time will do.
        () => {},
      );
    };
    document.addEventListener("visibilitychange", onFront);
    // A window that was only behind another one was never hidden.
    window.addEventListener("focus", onFront);
    return () => {
      gone = true;
      document.removeEventListener("visibilitychange", onFront);
      window.removeEventListener("focus", onFront);
    };
  }, [on, newer]);
  return newer;
}

export const NewVersionContext = createContext(false);
