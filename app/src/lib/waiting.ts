import type { WaitingItem } from "../../contract";

/** In the bot's own order (`KINDS` in bot/engine/waiting.py): most pressing first. */
export const WAITING_KINDS = {
  secret_request: "Asks for a key",
  update_ready: "Bot update",
  peer_run_once: "Other machine asks",
  deploy: "Deploy",
  account: "Account",
  choice_pick: "Your pick",
  question: "Question",
  chain_paused: "Paused chain",
  resume_parent: "Resume parent",
  merge_failed: "Merge failed",
  merge_held: "Held merge",
  failed_run: "Failed",
  manual_recovery: "Needs manual recovery",
  ready_to_merge: "Ready to merge",
  open_items: "Open items",
  decided_away: "Decided while you were away",
  your_turn: "Your turn",
} as const;

export type WaitingKind = keyof typeof WAITING_KINDS;

const ORDER = Object.keys(WAITING_KINDS);
const rank = (kind: string): number => {
  const i = ORDER.indexOf(kind);
  return i < 0 ? ORDER.length : i;
};

export const isWaitingKind = (kind: string): kind is WaitingKind => Object.hasOwn(WAITING_KINDS, kind);

/** A kind this app does not know reads as its own name. */
export function waitingLabel(kind: string): string {
  if (isWaitingKind(kind)) return WAITING_KINDS[kind];
  const name = kind.replaceAll("_", " ");
  return name.charAt(0).toUpperCase() + name.slice(1);
}

/** Most pressing kind first, the longest wait first inside a kind. */
export const sortWaiting = (items: readonly WaitingItem[]): WaitingItem[] =>
  [...items].sort(
    (a, b) => rank(a.kind) - rank(b.kind) || (a.since ?? Infinity) - (b.since ?? Infinity),
  );

const ANSWERABLE = new Set(["secret_request", "peer_run_once", "choice_pick", "question", "chain_paused", "resume_parent"]);

/** Whether it takes an answer, and not a look. */
export const wantsAnswer = (kind: string): boolean => ANSWERABLE.has(kind);

const HERE = new Map([
  ["choice_pick", "Answer here"],
  ["question", "Answer here"],
  ["merge_held", "Decide here"],
  ["ready_to_merge", "Decide here"],
]);

/** What to call the way to its thread, when that is where it is settled. Null for what only Discord can do. */
export const settledHere = (kind: string): string | null => HERE.get(kind) ?? null;
