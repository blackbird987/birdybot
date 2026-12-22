import type { WaitingItem } from "../../contract";

/** In the bot's own order (`KINDS` in bot/engine/waiting.py): most pressing first. */
export const WAITING_KINDS = {
  secret_request: { label: "Key requests", short: "key" },
  update_ready: { label: "Bot update", short: "update" },
  peer_run_once: { label: "Other machine asks", short: "machine" },
  deploy: { label: "Deploys", short: "deploy" },
  account: { label: "Accounts", short: "account" },
  choice_pick: { label: "Waiting on your pick", short: "pick" },
  question: { label: "Questions", short: "question" },
  chain_paused: { label: "Paused chains", short: "paused" },
  resume_parent: { label: "Resume parent", short: "resume" },
  merge_failed: { label: "Merge failed", short: "merge failed" },
  merge_held: { label: "Held merges", short: "held" },
  failed_run: { label: "Failed", short: "failed" },
  manual_recovery: { label: "Needs manual recovery", short: "recovery" },
  ready_to_merge: { label: "Ready to merge", short: "ready" },
  open_items: { label: "Open items", short: "open" },
  decided_away: { label: "Decided while you were away", short: "decided" },
  your_turn: { label: "Your turn", short: "your turn" },
} as const;

export type WaitingKind = keyof typeof WAITING_KINDS;

const ORDER = Object.keys(WAITING_KINDS);
const rank = (kind: string): number => {
  const i = ORDER.indexOf(kind);
  return i < 0 ? ORDER.length : i;
};

const isKind = (kind: string): kind is WaitingKind => Object.hasOwn(WAITING_KINDS, kind);

/** A kind this app does not know reads as its own name. */
export function waitingLabel(kind: string): { label: string; short: string } {
  if (isKind(kind)) return WAITING_KINDS[kind];
  const name = kind.replaceAll("_", " ");
  return { label: name.charAt(0).toUpperCase() + name.slice(1), short: name };
}

/** Most pressing kind first, the longest wait first inside a kind. */
export const sortWaiting = (items: readonly WaitingItem[]): WaitingItem[] =>
  [...items].sort(
    (a, b) => rank(a.kind) - rank(b.kind) || (a.since ?? Infinity) - (b.since ?? Infinity),
  );

export function groupWaiting(
  items: readonly WaitingItem[],
): { kind: string; items: WaitingItem[] }[] {
  const groups = Map.groupBy(sortWaiting(items), (item) => item.kind);
  return [...groups].map(([kind, group]) => ({ kind, items: group }));
}
