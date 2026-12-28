import type { ActiveSessions, FamilySummary, HomeResponse, LiveSession, ThreadSummary } from "../../contract";
import { waitingGroup } from "./sessions";

/*
 * What you just sent, laid over what the bot last said. Without it a session
 * you answered would stay in the inbox until the next answer comes in.
 *
 * Only for as long as the bot cannot know better. It compares two moments on
 * the bot's own clock and never looks at the one of this device.
 */

/** A session something was sent to from here. */
export interface OnItsWay {
  threadId: string;
  title: string;
  repo: string;
  /** When the bot took it, in its own seconds. Null while it is being sent. */
  at: number | null;
}

/** A turn that did not start by now is not going to. */
export const COUNTS_FOR = 60;

/** Whether this still says more about its session than the answer itself does. */
function counts({ threadId, at }: OnItsWay, { generated_at, waiting, running, resting }: ActiveSessions): boolean {
  if (running.some((s) => s.thread_id === threadId)) return false;
  if (at === null) return true;
  if (generated_at - at > COUNTS_FOR) return false;
  // It asked or answered since, or it is held, or it rests again.
  return ![...waiting, ...resting].some((item) => item.thread_id === threadId && item.since !== null && item.since > at);
}

const COUNTED = { waiting: "needs_you", your_turn: "your_turn", failed: "failed", resting: "resting", snoozed: "snoozed" } as const;

/** The same family with these members at work. */
function atWork(family: FamilySummary, ids: ReadonlySet<string>): FamilySummary {
  const members = family.active.filter((m) => ids.has(m.id));
  if (members.length === 0 && !ids.has(family.parent.id)) return family;
  const totals = { ...family.counts };
  for (const { state } of members) {
    if (!(state in COUNTED)) continue;
    totals[COUNTED[state as keyof typeof COUNTED]] -= 1;
    totals.running += 1;
  }
  const working = (thread: ThreadSummary): ThreadSummary => (ids.has(thread.id) ? { ...thread, state: "running" } : thread);
  return { ...family, parent: working(family.parent), counts: totals, active: family.active.map(working) };
}

/** The same answer with those sessions at work. `belongs`: whether one is on this page at all. */
export function layOver<T extends ActiveSessions>(
  page: T,
  sends: readonly OnItsWay[],
  belongs: (send: OnItsWay) => boolean = () => true,
): T {
  const left = sends.filter((send) => belongs(send) && counts(send, page));
  if (left.length === 0) return page;
  const ids = new Set(left.map((send) => send.threadId));
  const extra = left.map(({ threadId, title, repo, at }): LiveSession => ({
    instance_id: "", thread_id: threadId, repo, title, headline: at === null ? "Sending" : "Just sent", activity: "",
    started_at: at ?? page.generated_at, context_pct: null, state: "running",
  }));
  return {
    ...page,
    waiting: page.waiting.filter((item) => item.thread_id === null || !ids.has(item.thread_id)),
    snoozed: page.snoozed.filter((item) => item.thread_id === null || !ids.has(item.thread_id)),
    resting: page.resting.filter((item) => !ids.has(item.thread_id)),
    running: [...page.running, ...extra],
    families: page.families.map((family) => atWork(family, ids)),
  };
}

/** Home also counts for each project. */
export function layOverHome(home: HomeResponse, sends: readonly OnItsWay[]): HomeResponse {
  const page = layOver(home, sends);
  if (page === home) return home;
  const asks = ({ waiting }: HomeResponse, name: string) =>
    waiting.filter((item) => item.repo === name && waitingGroup(item, home.generated_at) === "needs_you").length;
  const runs = ({ running }: HomeResponse, name: string) => running.filter((s) => s.repo === name).length;
  return {
    ...page,
    repos: home.repos.map((repo) => ({
      ...repo,
      waiting: repo.waiting + asks(page, repo.name) - asks(home, repo.name),
      running: repo.running + runs(page, repo.name) - runs(home, repo.name),
    })),
  };
}
