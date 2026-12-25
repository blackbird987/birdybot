import type {
  ActiveSessions, FamilyDone, FamilySummary, LiveSession, Round, SnoozedItem, ThreadState, ThreadSummary, WaitingItem,
} from "../../contract";
import { sortWaiting } from "./waiting";

/*
 * Which session goes where, on the home screen and on a project's page.
 *
 * A row may only move when the state of its session changes. So nothing here
 * looks at the last activity: a line of output must never reorder a list that
 * somebody is about to tap.
 */

const DAY = 86_400;
/** An answered session leaves the active ones after this many seconds. */
export const YOUR_TURN_FOR = 2 * DAY;
/** A failed one asks for attention for this many seconds. */
export const FAILED_FOR = 3 * DAY;

/** Since when it asks: one that was put off starts again when it comes back. */
const asksSince = ({ since, back_at }: WaitingItem): number | null => (since === null ? null : Math.max(since, back_at ?? 0));

/** Where one waiting item counts. Null when it is too old to ask for anything. */
export function waitingGroup(item: WaitingItem, now: number): "needs_you" | "your_turn" | null {
  const asked = asksSince(item);
  const age = asked === null ? 0 : now - asked;
  if (item.kind === "your_turn") return age > YOUR_TURN_FOR ? null : "your_turn";
  if (item.kind === "failed_run" && age > FAILED_FOR) return null;
  return "needs_you";
}

/** One row: a session, a whole family, or something that has no thread. */
export interface Entry {
  key: string;
  /** What it waits on, most pressing first. Empty when it is not waiting. */
  waiting: WaitingItem[];
  live: LiveSession[];
  family: FamilySummary | null;
  /** Null where the answer did not bring the thread along. */
  thread: ThreadSummary | null;
}

export interface Groups {
  needsYou: Entry[];
  yourTurn: Entry[];
  /** Working, or about to: nothing to do here until it answers. */
  running: Entry[];
  /** Pinned, and nothing else is going on. */
  pinned: Entry[];
  /** Put off, session by session, the first to come back first. */
  snoozed: SnoozedItem[];
}

/**
 * Whether a session started others that are still at it. Then its own answer
 * only waits for theirs. A branch goes its own way, so that one does not count.
 */
const waitsForOthers = (family: FamilySummary | null, id: string | null): boolean =>
  family?.active.some(
    ({ parent, state }) => parent?.thread_id === id && parent.link === "spawn" && (state === "running" || state === "queued"),
  ) ?? false;

/**
 * Sorts what is active into its groups. Each session is in one group, once: in
 * the most pressing one that fits. A family is one entry, in the most pressing
 * group of any of its members. What runs is folded away, so an answer comes
 * before it: a member that still works must not hide that another one is done.
 */
export function groupSessions(
  { generated_at: now, waiting, running, snoozed, families }: ActiveSessions,
  threads: readonly ThreadSummary[] = [],
): Groups {
  const familyOf = new Map(families.flatMap((f) => [f.parent, ...f.active].map((t) => [t.id, f] as const)));
  const threadOf = new Map(threads.map((t) => [t.id, t]));

  interface Unit extends Omit<Entry, "waiting"> {
    needs: WaitingItem[];
    turns: WaitingItem[];
    pinned: boolean;
  }
  const units = new Map<string, Unit>();
  const unit = (threadId: string | null, fallback: string): Unit => {
    const family = (threadId !== null && familyOf.get(threadId)) || null;
    const id = family?.parent.id ?? threadId;
    const key = id ?? fallback;
    let found = units.get(key);
    if (!found) {
      const thread = family?.parent ?? (id === null ? undefined : threadOf.get(id)) ?? null;
      found = { key, needs: [], turns: [], live: [], family, thread, pinned: thread?.pinned ?? false };
      units.set(key, found);
    }
    return found;
  };

  const working = new Set(running.map((s) => s.thread_id));
  for (const item of sortWaiting(waiting)) {
    const group = waitingGroup(item, now);
    if (group === "needs_you") unit(item.thread_id, item.key).needs.push(item);
    if (group === "your_turn") {
      const { family, turns } = unit(item.thread_id, item.key);
      // At work again itself, then that answer is an old one.
      const old = item.thread_id !== null && working.has(item.thread_id);
      if (!old && !waitsForOthers(family, item.thread_id)) turns.push(item);
    }
  }
  for (const live of running) unit(live.thread_id, live.thread_id).live.push(live);
  for (const family of families) unit(family.parent.id, family.parent.id);
  for (const { id, pinned } of threads) if (pinned) unit(id, id);

  const asleep = new Set(snoozed.map((item) => item.thread_id));
  const groups: Groups = { needsYou: [], yourTurn: [], running: [], pinned: [], snoozed };
  for (const { needs, turns, pinned, ...entry } of units.values()) {
    const busy = entry.live.length > 0 || (entry.family?.counts.running ?? 0) > 0;
    if (needs.length > 0) groups.needsYou.push({ ...entry, waiting: needs });
    else if (turns.length > 0) groups.yourTurn.push({ ...entry, waiting: turns });
    else if (busy) groups.running.push({ ...entry, waiting: [] });
    else if (pinned && !asleep.has(entry.key)) groups.pinned.push({ ...entry, waiting: [] });
  }

  const started = (e: Entry) => Math.max(0, ...e.live.map((s) => s.started_at));
  const since = ({ waiting: [item] }: Entry) => (item && asksSince(item)) ?? now;
  groups.running.sort((a, b) => started(b) - started(a));
  groups.yourTurn.sort((a, b) => since(b) - since(a));
  return groups;
}

/** `3 working, 1 stalled, 1 queued`: what is behind the folded line, session by session. */
export function workingText(running: readonly Entry[]): string {
  const counts = { running: 0, stalled: 0, queued: 0 };
  for (const { live, family } of running) {
    for (const { state } of live) counts[state] += 1;
    if (live.length === 0) counts.running += family?.counts.running ?? 0;
  }
  const parts = [[counts.running, "working"], [counts.stalled, "stalled"], [counts.queued, "queued"]] as const;
  return parts.filter(([n]) => n > 0).map(([n, word]) => `${n} ${word}`).join(", ");
}

/** What an inbox with nothing in it says, or null when there is something in it. */
export function emptyInbox({ needsYou, yourTurn, running, snoozed }: Groups, notSent: number): string | null {
  if (needsYou.length + yourTurn.length + notSent > 0) return null;
  return running.length + snoozed.length > 0 ? "Nothing needs you right now" : "Nothing needs you and nothing is running";
}

/** Whether anything in this family keeps it out of the archive. */
export function isFamilyActive(family: FamilySummary, active: ActiveSessions): boolean {
  const { needsYou, running, yourTurn } = groupSessions({ ...active, families: [family] });
  const members = new Set([family.parent, ...family.active].map((t) => t.id));
  if (active.snoozed.some(({ thread_id: id }) => id !== null && members.has(id))) return true;
  return family.parent.pinned || [...needsYou, ...running, ...yourTurn].some((e) => e.family !== null);
}

/** `1 needs you, 2 running, 24 done`: only what there is. */
export function familyText({ counts }: FamilySummary): string {
  const parts = [
    [counts.needs_you, counts.needs_you === 1 ? "needs you" : "need you"],
    [counts.running, "running"],
    [counts.your_turn, "your turn"],
    [counts.failed, "failed"],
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

const PRESSING: ThreadState[] = ["waiting", "running", "queued", "your_turn", "failed", "snoozed"];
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
