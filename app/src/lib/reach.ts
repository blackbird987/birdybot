import { useSyncExternalStore } from "react";
import { NoAnswer, Refused } from "./refused";

/*
 * Whether the last question of a page got an answer, and if not, how far it came.
 * The page the worker shows when the app is opened says the same (public/worker.js),
 * and so do the screens of the installed apps (docs/design/shells.md).
 */

/** `pc`: nothing answered. `bot`: only what stands in front of the bot did. */
export type Away = "pc" | "bot";

export const AWAY: Record<Away, string> = {
  pc: "The PC can\u2019t be reached. Most likely Tailscale is off on this device. Or that PC is off, asleep or not on the internet.",
  bot: "The bot isn\u2019t answering right now. It may be starting.",
};

/** The bot itself never gives a 502 (pinned in scripts/test_app_server.py). `tailscale serve` does, when nothing is behind it. */
export const isProxys = (status: number, code: unknown): boolean => status === 502 && code == null;

/** Null when the bot answered, whatever it said. */
export function awayBy(error: unknown): Away | null {
  if (error instanceof NoAnswer) return "pc";
  return error instanceof Refused && isProxys(error.status, error.code) ? "bot" : null;
}

let away: Away | null = null;
const listeners = new Set<() => void>();

export function noteAway(now: Away | null): void {
  if (now === away) return;
  away = now;
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useAway = (): Away | null => useSyncExternalStore(subscribe, () => away);
