import { useSyncExternalStore } from "react";

/** What Chrome sends when it can install this page. TypeScript does not know it. */
interface InstallOffer extends Event {
  prompt(): Promise<{ outcome: "accepted" | "dismissed" }>;
}

/**
 * How installing this page from the browser stands. `none` is no offer: the
 * browser never makes one, not yet, or the owner said no to it.
 */
export type Install = "none" | "offered" | "asking" | "accepted" | "installed";

let state: Install = "none";
let offer: InstallOffer | null = null;
const readers = new Set<() => void>();
/** Read through this: TypeScript does not see that `set`, or an event during an `await`, changed it. */
const now = () => state;

function set(next: Install): void {
  state = next;
  for (const read of readers) read();
}

/**
 * Starts to listen, before the first render: Chrome makes its offer once and
 * does not wait for a page that shows it. Gives back a way to stop.
 */
export function listenForInstall(): () => void {
  const offered = (event: Event) => {
    // The page has a button of its own, so no bar from Chrome.
    event.preventDefault();
    offer = event as InstallOffer;
    if (now() !== "asking") set("offered");
  };
  // Also when it was installed from Chrome's own menu.
  const installed = () => {
    offer = null;
    set("installed");
  };
  window.addEventListener("beforeinstallprompt", offered);
  window.addEventListener("appinstalled", installed);
  return () => {
    window.removeEventListener("beforeinstallprompt", offered);
    window.removeEventListener("appinstalled", installed);
    offer = null;
    set("none");
  };
}

/** Lets Chrome ask. Only after a tap, and an offer is good for one time. */
export async function install(): Promise<void> {
  if (!offer || now() === "asking") return;
  const asked = offer;
  offer = null;
  set("asking");
  let accepted = false;
  try {
    accepted = (await asked.prompt()).outcome === "accepted";
  } catch {
    // Chrome did not ask after all, the same as a no.
  }
  // It can be on the phone before Chrome says what was answered.
  if (now() === "asking") set(accepted ? "accepted" : offer ? "offered" : "none");
}

const subscribe = (read: () => void) => {
  readers.add(read);
  return () => void readers.delete(read);
};

export const useInstall = (): Install => useSyncExternalStore(subscribe, now);

/** Whether this page was installed from a browser and runs in that window. For the apps in `shells/` ask `shellOf`. */
export function hasOwnWindow(): boolean {
  return window.matchMedia?.("(display-mode: standalone)").matches ?? false;
}
