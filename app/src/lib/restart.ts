import { useSyncExternalStore } from "react";

/*
 * That the bot starts again was asked for from here, or it said so itself.
 * Then no answer for a while is as it should be, and the page says that.
 */

/** Longer than this it is something else. */
export const AT_MOST = 5 * 60_000;

let until = 0;
const listeners = new Set<() => void>();
const tell = () => listeners.forEach((listener) => listener());

/** Once the bot is about to do it. */
export function expectRestart(): void {
  until = Date.now() + AT_MOST;
  tell();
  window.setTimeout(tell, AT_MOST);
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useRestarting = (): boolean => useSyncExternalStore(subscribe, () => Date.now() < until);
