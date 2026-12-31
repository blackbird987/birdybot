import type { WaitingItem } from "../../contract";
import { clock, date, when } from "./format";

/** In the bot's own order (`_RANK` in bot/engine/waiting.py): most pressing first. */
export const WAITING_KINDS = {
  secret_request: "Asks for a key",
  update_ready: "Bot update",
  peer_run_once: "Other machine asks",
  deploy: "Deploy",
  account: "Account",
  notice_ask: "Needs a look",
  notice_wrong: "Went wrong",
  notice_news: "News",
  start_pick: "Start now or later?",
  choice_pick: "Your pick",
  question: "Question",
  chain_paused: "Paused chain",
  resume_parent: "Resume parent",
  merge_failed: "Merge failed",
  merge_held: "Held merge",
  failed_run: "Failed",
  manual_recovery: "Needs manual recovery",
  ready_to_merge: "Ready to merge",
  late_wait: "Did not go on",
  owner_wait: "Waits for you",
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

/** Where what it says is enough: the icon beside it already tells a question from an answer. */
const SPEAKS_FOR_ITSELF: ReadonlySet<string> = new Set(["question", "choice_pick", "chain_paused", "your_turn"]);

/** Where what the bot says is about the button on its card in Discord. */
const SAID_HERE: { readonly [kind in string]?: string } = {
  update_ready: "Ready to install",
  resume_parent: "The sessions it started are done",
};

const capital = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

/** What something that waits says in one line. */
export function waitingText({ kind, detail, since }: WaitingItem, now: number): string {
  const here = SAID_HERE[kind];
  if (here !== undefined) return here;
  const label = kind === "late_wait" && since !== null ? `Should have gone on ${lateSince(since, now)}` : waitingLabel(kind);
  if (!detail) return label;
  if (SPEAKS_FOR_ITSELF.has(kind)) return capital(detail);
  return `${label}${label.endsWith("?") ? "" : ":"} ${detail}`;
}

/** What a notice says under its title, which mostly is its kind already. */
export function noticeText(item: WaitingItem, now: number): string {
  return item.detail && item.title === waitingLabel(item.kind) && !(item.kind in SAID_HERE) ? capital(item.detail) : waitingText(item, now);
}

/** `3 times since 14:20`, for what happened more than once. */
export function timesText({ count, since }: WaitingItem, now: number): string | null {
  if (count < 2) return null;
  return since === null ? `${count} times` : `${count} times since ${date(since) === date(now) ? clock(since) : when(since, now)}`;
}

/** `at 14:20` today, `on 2 Jan, 14:20` before that. */
const lateSince = (at: number, now: number): string => (date(at) === date(now) ? `at ${clock(at)}` : `on ${when(at, now)}`);
