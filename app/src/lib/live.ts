import type { LiveCardHead } from "../../contract";
import { MINUTE, since, span } from "./format";

/**
 * Whether a card should have been updated since. The server says so too, but
 * its last answer can be old itself.
 */
export const isStale = ({ stale, every, updated_at: at }: LiveCardHead, now: number): boolean =>
  stale || (every !== null && at !== null && now - at > Math.max(2 * every, every + 2 * MINUTE));

/** `Old: last update 3 h ago, normally every 5 min.` */
export function staleText({ every, updated_at: at }: LiveCardHead, now: number): string {
  const last = at === null ? "not updated in time" : `last update ${since(at, now)}`;
  return `Old: ${last}${every === null ? "" : `, normally every ${span(every)}`}.`;
}

/** `7 days, 4 min ago` */
export const cardAge = ({ scope, updated_at: at }: LiveCardHead, now: number): string =>
  [scope, at === null ? null : since(at, now)].filter((part) => part !== null).join(", ");
