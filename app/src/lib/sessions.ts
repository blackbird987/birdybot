import type {
  ActiveSessions, FamilyDone, FamilySummary, LiveSession, Outcome, RestingItem, Round, SnoozedItem, ThreadState, ThreadSummary,
  WaitingItem,
} from "../../contract";
import { backAt } from "./later";
import { sortWaiting } from "./waiting";

/*
 * Which session goes where, on the home screen and on a project's page.
 *
 * A row may only move when the state of its session changes. So nothing here
 * looks at the last activity: a line of output must never reorder a list that
 * somebody is about to tap.
 */

const DAY = 86_400;
/** Something of a session leaves the inbox after this many seconds, for the archive of its project. */
export const INBOX_FOR = 2 * DAY;
/** They wait for the owner without being a session, and never get too old. */
const NOTICES: ReadonlySet<string> = new Set([
  "deploy", "update_ready", "account", "peer_run_once", "notice_ask", "notice_wrong", "notice_news",
]);
/** What the bot says about itself, most pressing first. The other notices each belong to a project. */
const FROM_BOT = ["account", "notice_ask", "notice_wrong", "notice_news"];
/** There is an answer, and nothing that needs one. */
const YOUR_TURN: ReadonlySet<string> = new Set(["late_wait", "owner_wait", "open_items", "decided_away", "your_turn"]);

/** Since when it asks: one that was put off starts again when it comes back. */
const asksSince = ({ since, back_at }: WaitingItem): number | null => (since === null ? null : Math.max(since, back_at ?? 0));

/** `asks_for_owner` in bot/app_server/model.py, to the letter. Null when it is too old to ask for anything. */
export function waitingGroup(item: WaitingItem, now: number): "notice" | "needs_you" | "your_turn" | null {
  if (item.thread_id === null || NOTICES.has(item.kind)) return "notice";
  const asked = asksSince(item);
  if (asked !== null && now - asked > INBOX_FOR) return null;
  return YOUR_TURN.has(item.kind) ? "your_turn" : "needs_you";
}

/** One row: a session or a whole family. */
export interface Entry {
  key: string;
  /** What it waits on, most pressing first. Empty when it is not waiting. */
  waiting: WaitingItem[];
  live: LiveSession[];
  /** What goes on by itself in it, later. */
  resting: RestingItem[];
  family: FamilySummary | null;
  /** Null where the answer did not bring the thread along. */
  thread: ThreadSummary | null;
}

export interface Groups {
  /** What you can do something about, the newest first. */
  inbox: Entry[];
  /** Working, or about to: nothing to do here until it answers. */
  working: Entry[];
  /** Nothing works in it and nothing asks. It goes on by itself, the first to do so first. */
  resting: Entry[];
  /** Pinned, and nothing else is going on. The one pinned first on top. */
  pinned: Entry[];
  /** Put off, session by session, the first to come back first. */
  snoozed: SnoozedItem[];
  /** What the bot has to say itself: what asks for something first, and then the newest. */
  bot: WaitingItem[];
  /** What else waits for the owner and is not a session. */
  notices: WaitingItem[];
  /** What came of what the owner had done about those. */
  outcomes: Outcome[];
}

const OTHERS_WAIT_FOR: ReadonlySet<ThreadState> = new Set(["running", "queued", "resting"]);

/**
 * Whether a session started others that are still at it. Then its own answer
 * only waits for theirs. A branch goes its own way, so that one does not count.
 */
const waitsForOthers = (family: FamilySummary | null, id: string | null): boolean =>
  family?.active.some(
    ({ parent, state }) => parent?.thread_id === id && parent.link === "spawn" && OTHERS_WAIT_FOR.has(state),
  ) ?? false;

/** Since the newest thing that it asks or answered. What has no time is new. */
export const askedAt = ({ waiting }: Entry): number | null =>
  waiting.reduce<number | null>((newest, item) => {
    const at = asksSince(item);
    return at === null || newest === null ? null : Math.max(newest, at);
  }, 0);

/** When the first thing in it goes on by itself. Null when nobody knows. */
const goesOnAt = (resting: readonly RestingItem[]): number | null => {
  const times = resting.flatMap(({ until }) => (until === null ? [] : [until]));
  return times.length === 0 ? null : Math.min(...times);
};

/**
 * Sorts what is active into its groups. Each session is in one group, once: in
 * the most pressing one that fits. A family is one entry, in the most pressing
 * group of any of its members. What works or rests is folded away, so an answer
 * comes before it: a member that still works must not hide that another one is
 * done.
 *
 * `pinsApart`: a pinned one that works or goes on by itself stays with the
 * other pinned ones. On a project's page, where that group is drawn.
 */
export function groupSessions(
  { generated_at: now, waiting, running, resting, snoozed, families, outcomes }: ActiveSessions,
  threads: readonly ThreadSummary[] = [],
  pinsApart = false,
): Groups {
  const familyOf = new Map(families.flatMap((f) => [f.parent, ...f.active].map((t) => [t.id, f] as const)));
  const threadOf = new Map(threads.map((t) => [t.id, t]));

  interface Unit extends Entry {
    turns: WaitingItem[];
    pinned: boolean;
  }
  const units = new Map<string, Unit>();
  const unit = (threadId: string): Unit => {
    const family = familyOf.get(threadId) ?? null;
    const key = family?.parent.id ?? threadId;
    let found = units.get(key);
    if (!found) {
      const thread = family?.parent ?? threadOf.get(key) ?? null;
      found = { key, waiting: [], turns: [], live: [], resting: [], family, thread, pinned: thread?.pinned ?? false };
      units.set(key, found);
    }
    return found;
  };

  const working = new Set(running.map((s) => s.thread_id));
  const groups: Groups = { inbox: [], working: [], resting: [], pinned: [], snoozed, bot: [], notices: [], outcomes };
  for (const item of sortWaiting(waiting)) {
    const { thread_id: id } = item;
    const group = waitingGroup(item, now);
    if (FROM_BOT.includes(item.kind)) groups.bot.push(item);
    else if (group === "notice" || id === null) groups.notices.push(item);
    else if (group === "needs_you") unit(id).waiting.push(item);
    else if (group === "your_turn") {
      const { family, turns } = unit(id);
      // At work again itself, or waiting for others: then that answer is an old one.
      if (!working.has(id) && !waitsForOthers(family, id)) turns.push(item);
    }
  }
  for (const live of running) unit(live.thread_id).live.push(live);
  for (const rest of resting) unit(rest.thread_id).resting.push(rest);
  for (const family of families) unit(family.parent.id);
  for (const { id, pinned } of threads) if (pinned) unit(id);

  const asleep = new Set(snoozed.map((item) => item.thread_id));
  for (const { turns, pinned, ...entry } of units.values()) {
    entry.waiting.push(...turns);
    const { running: work = 0, resting: rest = 0 } = entry.family?.counts ?? {};
    if (entry.waiting.length > 0) groups.inbox.push(entry);
    else if (pinned && pinsApart && !asleep.has(entry.key)) groups.pinned.push(entry);
    else if (entry.live.length > 0 || work > 0) groups.working.push(entry);
    else if (entry.resting.length > 0 || rest > 0) groups.resting.push(entry);
    else if (pinned && !asleep.has(entry.key)) groups.pinned.push(entry);
  }

  const started = (e: Entry) => Math.max(0, ...e.live.map((s) => s.started_at));
  const asked = (e: Entry) => askedAt(e) ?? now;
  const goesOn = (e: Entry) => goesOnAt(e.resting) ?? Infinity;
  const byTime = (a: number, b: number) => (a === b ? 0 : a - b);
  groups.bot.sort((a, b) => FROM_BOT.indexOf(a.kind) - FROM_BOT.indexOf(b.kind) || byTime(b.since ?? now, a.since ?? now));
  groups.inbox.sort((a, b) => byTime(asked(b), asked(a)));
  groups.working.sort((a, b) => byTime(started(b), started(a)));
  groups.resting.sort((a, b) => byTime(goesOn(a), goesOn(b)));
  groups.pinned.sort((a, b) => (a.thread?.pinned_at ?? 0) - (b.thread?.pinned_at ?? 0));
  return groups;
}

/** One session by itself, also when it is one of a family: how it stands, by the same rules as above. */
export function entryOf({ generated_at: now, waiting, running, resting, families }: ActiveSessions, thread: ThreadSummary): Entry {
  const { id } = thread;
  const own = <T extends { thread_id: string | null }>(items: readonly T[]) => items.filter((item) => item.thread_id === id);
  const live = own(running);
  const family = families.find(({ parent, active }) => parent.id === id || active.some((member) => member.id === id)) ?? null;
  const items = sortWaiting(own(waiting));
  const turns = live.length > 0 || waitsForOthers(family, id) ? [] : items.filter((item) => waitingGroup(item, now) === "your_turn");
  return {
    key: id,
    waiting: [...items.filter((item) => waitingGroup(item, now) === "needs_you"), ...turns],
    live,
    resting: own(resting),
    family: null,
    thread,
  };
}

/** `3 working, 1 stalled, 1 queued`: what is behind the folded line, session by session. */
export function workingText(working: readonly Entry[]): string {
  const counts = { running: 0, stalled: 0, queued: 0 };
  for (const { live, family } of working) {
    for (const { state } of live) counts[state] += 1;
    if (live.length === 0) counts.running += family?.counts.running ?? 0;
  }
  const parts = [[counts.running, "working"], [counts.stalled, "stalled"], [counts.queued, "queued"]] as const;
  return parts.filter(([n]) => n > 0).map(([n, word]) => `${n} ${word}`).join(", ");
}

/** `20 waiting, next at 14:20`: what goes on by itself, and when the first does. */
export function restingText(resting: readonly Entry[], now: number): string {
  const next = goesOnAt(resting.flatMap((entry) => entry.resting));
  return `${resting.length} waiting${next === null ? "" : `, next ${next <= now ? "any moment" : backAt(next, now)}`}`;
}

const NOTICE_WORDS: Readonly<Record<string, readonly [string, string]>> = {
  deploy: ["deploy", "deploys"],
  update_ready: ["bot update", "bot updates"],
  account: ["account", "accounts"],
  notice_ask: ["thing to look at", "things to look at"],
  notice_wrong: ["thing that went wrong", "things that went wrong"],
  notice_news: ["piece of news", "pieces of news"],
  peer_run_once: ["question from another machine", "questions from another machine"],
};

/** `3 deploys, 1 account`. */
export function noticesText(notices: readonly WaitingItem[]): string {
  const counts = new Map<string, number>();
  for (const { kind } of notices) {
    const name = Object.hasOwn(NOTICE_WORDS, kind) ? kind : "";
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  return [...counts].map(([kind, n]) => `${n} ${NOTICE_WORDS[kind]?.[n === 1 ? 0 : 1] ?? "more"}`).join(", ");
}

/** What an inbox with nothing in it says, or null when there is something in it. */
export function emptyInbox({ inbox, working, resting, snoozed, bot, notices }: Groups, notSent: number): string | null {
  if (inbox.length + notSent > 0) return null;
  if (bot.length + notices.length > 0) return "No session needs you right now";
  return working.length + resting.length + snoozed.length > 0
    ? "Nothing needs you right now"
    : "Nothing needs you and nothing is running";
}

/** Whether anything in this family keeps it out of the archive. `_is_active` in bot/app_server/model.py. */
export function isFamilyActive(family: FamilySummary, active: ActiveSessions): boolean {
  const { inbox, working, resting } = groupSessions({ ...active, families: [family] });
  const members = new Set([family.parent, ...family.active].map((t) => t.id));
  if (active.snoozed.some(({ thread_id: id }) => id !== null && members.has(id))) return true;
  return family.parent.pinned || [...inbox, ...working, ...resting].some((e) => e.family !== null);
}

/** `1 needs you, 2 running, 24 done`: only what there is. */
export function familyText({ counts }: FamilySummary): string {
  const parts = [
    [counts.needs_you, counts.needs_you === 1 ? "needs you" : "need you"],
    [counts.running, "running"],
    [counts.your_turn, "your turn"],
    [counts.failed, "failed"],
    [counts.resting, "waiting"],
    [counts.snoozed, "snoozed"],
    [counts.done, "done"],
  ] as const;
  return parts.filter(([n]) => n > 0).map(([n, word]) => `${n} ${word}`).join(", ") || "no members";
}

export const familySize = ({ counts }: FamilySummary): number => Object.values(counts).reduce((sum, n) => sum + n, 0);

/** Done members per project, the biggest group first. */
export function doneByRepo(done: readonly FamilyDone[]): { repo: string; count: number }[] {
  const sums = new Map<string, number>();
  for (const { repo, count } of done) sums.set(repo, (sums.get(repo) ?? 0) + count);
  return [...sums]
    .map(([repo, count]) => ({ repo, count }))
    .sort((a, b) => b.count - a.count || a.repo.localeCompare(b.repo));
}

const PRESSING: ThreadState[] = ["waiting", "running", "queued", "your_turn", "failed", "resting", "snoozed"];
const pressing = (state: ThreadState): number => {
  const i = PRESSING.indexOf(state);
  return i < 0 ? PRESSING.length : i;
};

/** What needs the owner first, then what runs. Inside a state the newest thread first. */
export const sortMembers = (members: readonly ThreadSummary[]): ThreadSummary[] =>
  [...members].sort(
    (a, b) => pressing(a.state) - pressing(b.state) || b.id.length - a.id.length || (a.id < b.id ? 1 : -1),
  );

/** Which wave of this family. A member counts its own waves, those say nothing here. */
export const roundIn = (family: FamilySummary, { parent }: ThreadSummary): Round | null =>
  parent?.thread_id === family.parent.id ? parent.round : null;

export interface RoundView {
  /** Null for the branches, and for what another member started. */
  round: Round | null;
  active: ThreadSummary[];
  done: FamilyDone[];
}

/**
 * The family wave by wave, the newest first and the branches last. `here` is
 * the member you are reading: it has a row of its own, also when it is done.
 */
export function familyRounds(family: FamilySummary, here: ThreadSummary): RoundView[] {
  let { active, done } = family;
  const roundOf = (member: ThreadSummary) => roundIn(family, member);
  if (here.id !== family.parent.id && active.every((m) => m.id !== here.id)) {
    const counted = done.find((d) => d.round === roundOf(here) && d.repo === here.repo);
    active = [...active, here];
    done = done.map((d) => (d === counted ? { ...d, count: d.count - 1 } : d)).filter((d) => d.count > 0);
  }
  const rounds = new Set([...active.map(roundOf), ...done.map((d) => d.round)]);
  return [...rounds]
    .sort((a, b) => (b ?? 0) - (a ?? 0))
    .map((round) => ({
      round,
      active: sortMembers(active.filter((m) => roundOf(m) === round)),
      done: done.filter((d) => d.round === round),
    }));
}
