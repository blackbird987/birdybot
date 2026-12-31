import type {
  ActiveSessions, ArchiveEntry, BranchEntry, FamilyDone, FamilySummary, HomeResponse, LiveSession, RepoResponse, RepoSummary, ThreadState, ThreadSummary, WaitingItem,
} from "../contract";
import { type Groups, groupSessions, isFamilyActive, roundIn, waitingGroup } from "../src/lib/sessions";
import { daysAgo, fakeId, fileKinds, hoursAgo, minutesAgo, NOW } from "./build";
import { BOOKLET, branched, liveMembers, members, parents, thread } from "./families";
import { livePageCount } from "./live";
import { MAIN_THREAD, mainThread } from "./main-thread";
import { ODD_THREAD, oddThread } from "./odd-thread";
import { settings } from "./settings";
import { deploys, outcomes, resting, snoozed, waiting } from "./waiting";

/** Older than the recording: its page has no events at all. */
export const OLD_THREAD = fakeId(399);

/** Long enough to break a row that does not expect it. */
export const LONG_REPO = "north-quay-lighthouse-restoration-and-visitor-planning";
/** Nothing ever happened in it. */
export const BLANK_REPO = "blank-slate";
/** Its archive takes more than one page. */
export const BUSY_REPO = "harbor";

const running: LiveSession[] = [
  mainThread.live!,
  {
    instance_id: "t-931", thread_id: fakeId(401), repo: "harbor", title: "Berth calendar for phones",
    headline: "Making the calendar fit a small screen", activity: "Running the tests, 118 of 240",
    started_at: minutesAgo(34), context_pct: 68, state: "running",
  },
  {
    instance_id: "q-932", thread_id: fakeId(402), repo: "moss-atlas", title: "Where the north slope photos went",
    headline: "Looking for 40 missing photos", activity: "No output for 9 minutes",
    started_at: minutesAgo(22), context_pct: null, state: "stalled",
  },
  {
    instance_id: "t-940", thread_id: fakeId(440), repo: LONG_REPO,
    title: "Find out why the stairwell lighting plan of the second gallery floor disagrees with the drawing from 1931 and with stairwell_lighting_plan_second_gallery_floor_final_v7_checked_by_two_people.pdf",
    headline: "Reading both drawings", activity: "Opening stairwell_lighting_plan_second_gallery_floor_final_v7_checked_by_two_people.pdf",
    started_at: minutesAgo(51), context_pct: 55, state: "running",
  },
  ...liveMembers,
];

/** What an old session was about, for an archive with some length. */
const VERBS = ["Check", "Move", "Rename", "Clean up", "Count", "Compare", "Redraw"];
const THINGS = ["the berth list", "the crane log", "the tide sign", "the ferry page", "the fee table", "the lock schedule", "the storm flags", "the visitor map", "the fuel prices"];

/** The very old ones have nothing on record, not even how they ended. */
const ended = (n: number): [ThreadState, string] =>
  n > 50 && n % 3 === 0 ? ["unknown", ""] : n % 11 === 7 ? ["killed", "Stopped, nothing was kept."] : ["completed", "Done and merged."];
const older: ThreadSummary[] = Array.from({ length: 63 }, (_, n) =>
  thread(500 + n, BUSY_REPO, `${VERBS[n % VERBS.length]} ${THINGS[n % THINGS.length]}`, ...ended(n), daysAgo(3 + n * 1.3)));

/** The bot's own word for where a waiting thread stands. */
function stateOf(item: WaitingItem): ThreadState {
  const group = waitingGroup(item, NOW);
  if (group === "your_turn") return "your_turn";
  // An old answer is only an answer, an old question stays one.
  if (group === null && item.kind === "your_turn") return "completed";
  return item.kind === "failed_run" ? "failed" : "waiting";
}

/** Every thread a link can lead to, newest first. */
export const summaries: ThreadSummary[] = [
  mainThread.thread,
  oddThread.thread,
  thread(401, "harbor", "Berth calendar for phones", "running", "Making the calendar fit a small screen", minutesAgo(1)),
  thread(402, "moss-atlas", "Where the north slope photos went", "running", "I have the folder list, now comparing it with the backup.", minutesAgo(9)),
  thread(440, LONG_REPO, running.find((s) => s.repo === LONG_REPO)!.title, "running", "Reading both drawings", minutesAgo(4)),
  thread(441, LONG_REPO, "Opening hours", "completed", "The new hours are on the site.", daysAgo(6)),
  thread(410, "kettle", "Lid sensor reads open", "completed", "Fixed: the sensor is read twice now, 50 ms apart.", minutesAgo(26)),
  thread(411, "paper-lantern", "Shipping prices for islands", "completed", "Merged. Six islands have their own price.", hoursAgo(1)),
  thread(412, "tide-tables", "Station photos", "completed", "All six photos are on the site.", hoursAgo(15)),
  thread(413, "copper-fox", "Fox sightings feed", "closed", "Thread closed after the merge.", hoursAgo(26)),
  thread(414, "harbor", "Try a map without labels", "killed", "Stopped halfway, nothing was kept.", daysAgo(2)),
  thread(415, "harbor", "House rules for berth names", "completed", "Letters for the quay, numbers from the lighthouse on.", daysAgo(20), { pinned: true, pinned_at: daysAgo(18) }),
  thread(416, "copper-fox", "Feed with closed trails", "failed", "The source is gone.", daysAgo(5)),
  { ...thread(399, "tide-tables", "First sketch of the tide chart", "closed", "The curve is smooth now, and it fits on a phone.", daysAgo(11)), id: OLD_THREAD },
  ...waiting
    .filter((w) => w.thread_id !== null)
    .map((w): ThreadSummary => ({
      id: w.thread_id!,
      title: w.title,
      repo: w.repo ?? "",
      state: stateOf(w),
      last_line: w.detail,
      last_activity_at: w.since ?? NOW,
      pinned: w.title === "Ferry times in spring",
      pinned_at: w.title === "Ferry times in spring" ? daysAgo(9) : null,
      target: w.target!,
      parent: w.title === "Moon phase on the chart" ? branched(BOOKLET) : null,
    })),
  ...resting.filter(({ why }) => why !== "others").map(({ thread_id, repo, title, what, since }) =>
    ({ ...thread(0, repo, title, "resting", what, since), id: thread_id })),
  ...snoozed.map(({ thread_id, repo, title, detail, since }) =>
    ({ ...thread(0, repo!, title, "snoozed", detail, since!), id: thread_id! })),
  ...parents,
  ...members,
  ...older,
].sort((a, b) => b.last_activity_at - a.last_activity_at);

const summaryOf = new Map(summaries.map((t) => [t.id, t]));

/** The thread at the top: a member can have split off again. */
function rootOf(t: ThreadSummary): ThreadSummary {
  const parent = t.parent && summaryOf.get(t.parent.thread_id);
  return parent ? rootOf(parent) : t;
}

const DONE = new Set<string>(["completed", "closed", "killed", "unknown"]);

/** Members that are only counted, newest first. */
export const doneMembers = (family: FamilySummary): ThreadSummary[] =>
  summaries.filter((t) => t.id !== family.parent.id && DONE.has(t.state) && rootOf(t).id === family.parent.id);

const families: FamilySummary[] = [...Map.groupBy(summaries, rootOf)].filter(([, all]) => all.length > 1).map(([parent, all]) => {
  const kids = all.filter((t) => t !== parent);
  const count = (...states: string[]) => kids.filter((t) => states.includes(t.state)).length;
  const family: FamilySummary = {
    parent,
    counts: {
      running: count("running", "queued"), needs_you: count("waiting"), your_turn: count("your_turn"),
      failed: count("failed"), resting: count("resting"), snoozed: count("snoozed"), done: count(...DONE),
    },
    active: kids.filter((t) => !DONE.has(t.state)),
    done: [],
  };
  const done = new Map<string, FamilyDone>();
  for (const member of kids.filter((t) => DONE.has(t.state))) {
    const { repo } = member;
    const round = roundIn(family, member);
    const group = done.get(`${round} ${repo}`) ?? { round, repo, count: 0 };
    done.set(`${round} ${repo}`, { ...group, count: group.count + 1 });
  }
  return { ...family, done: [...done.values()] };
});

export const familyOf = (id: string): FamilySummary | null => {
  const summary = summaryOf.get(id);
  const root = summary && rootOf(summary);
  return families.find((f) => f.parent === root) ?? null;
};

const repo = (name: string, description: string, hidden = false): RepoSummary => ({
  name,
  description,
  hidden,
  running: running.filter((s) => s.repo === name).length,
  waiting: waiting.filter((w) => w.repo === name && waitingGroup(w, NOW) === "needs_you").length,
  last_activity_at: summaries.find((t) => t.repo === name)?.last_activity_at ?? null,
});

const repos: RepoSummary[] = [
  repo("tide-tables", "High and low water for six stations, as charts and as a yearly booklet."),
  repo("harbor", "Berths, cranes and mooring fees for a small harbour."),
  repo("moss-atlas", "A field guide to mosses with maps and photos."),
  repo("kettle", "Firmware and app for a kettle that knows when to stop."),
  repo("copper-fox", "Trail maps for walkers, made to work offline."),
  repo("paper-lantern", "Web shop for handmade paper lanterns."),
  repo(LONG_REPO, "Plans, permits and opening hours for a lighthouse that is being repaired while people still climb it, with a waiting list for the second gallery floor."),
  repo(BLANK_REPO, ""),
  repo("orchard-cam", "Counts apples on two cameras.", true),
];

/** By the bot's own rule, `World.places`: held to it in contract/server.test.ts. */
export const placesOf = ({ inbox, bot, notices }: Groups): string[] => [
  ...inbox.flatMap((entry) => entry.waiting.map((item) => item.thread_id!)),
  ...[...bot, ...notices].map((item) => (item.kind === "deploy" ? `deploy:${item.repo}` : item.key)),
];

const everything: ActiveSessions = { generated_at: NOW, waiting, running, resting, snoozed, families, outcomes };

export const busyHome: HomeResponse = {
  ...everything,
  families: families.filter((f) => isFamilyActive(f, everything)),
  inbox: groupSessions(everything, []).inbox.length,
  inbox_places: placesOf(groupSessions(everything, [])),
  pinned: summaries.filter((t) => t.pinned).sort((a, b) => a.pinned_at! - b.pinned_at!),
  usage: [
    {
      label: "main", state: "ok",
      session_pct: 46, session_resets_at: NOW + 2.2 * 3600,
      week_pct: 78, week_resets_at: NOW + 2.6 * 86400,
      scoped: [{ name: "Largest model", pct: 91, resets_at: NOW + 2.6 * 86400 }],
      fetched_at: minutesAgo(3), stale: false,
      week_gone: 62.9, forecast: "At this pace the week is full on Wednesday.",
    },
    {
      label: "second", state: "signed_out",
      session_pct: null, session_resets_at: null,
      week_pct: 23, week_resets_at: NOW + 4.1 * 86400,
      scoped: [], fetched_at: hoursAgo(6), stale: true,
      week_gone: null, forecast: null,
    },
  ],
  repos,
  settings: settings(),
  voice: true,
  files: fileKinds,
};

export const emptyHome: HomeResponse = {
  generated_at: NOW,
  waiting: [],
  running: [],
  resting: [],
  snoozed: [],
  families: [],
  outcomes: [],
  inbox: 0,
  inbox_places: [],
  pinned: [],
  usage: [],
  repos: [],
  settings: settings(),
  voice: true,
  files: fileKinds,
};

const branches: Record<string, BranchEntry[]> = {
  "tide-tables": [
    { name: "work/t-906", title: "Wind term for the northern stations", state: "open", thread_id: MAIN_THREAD, at: minutesAgo(2) },
    { name: "work/t-902", title: "Charts use the offset of their own day", state: "merged", thread_id: MAIN_THREAD, at: minutesAgo(170) },
    { name: "work/t-880", title: "Station photos", state: "merged", thread_id: fakeId(412), at: hoursAgo(15) },
    { name: "work/t-611", title: "Try the charts in colour", state: "open", thread_id: null, at: daysAgo(24) },
  ],
  harbor: [
    { name: "work/t-931", title: "Berth calendar for phones", state: "open", thread_id: fakeId(401), at: minutesAgo(6) },
    ...older.slice(0, 14).map((t, n): BranchEntry => ({
      name: `work/t-${800 - n}`, title: t.title, state: "merged", thread_id: t.id, at: t.last_activity_at,
    })),
  ],
};

export interface RepoPage extends ActiveSessions {
  repo: RepoSummary;
  threads: ThreadSummary[];
  archive: ArchiveEntry[];
  branches: BranchEntry[];
  deploy: RepoResponse["deploy"];
  live_page: RepoResponse["live_page"];
  settings: RepoResponse["settings"];
  about: RepoResponse["about"];
  voice: boolean;
  files: RepoResponse["files"];
}

/** One project's page with its whole archive. The client cuts that into pages. */
export function repoPage(name: string): RepoPage | null {
  const summary = repos.find((r) => r.name === name);
  if (!summary) return null;
  const own = summaries.filter((t) => t.repo === name);
  const ownFamilies = families.filter((f) => f.parent.repo === name);
  const idsIn = (some: FamilySummary[]) => new Set(some.flatMap((f) => [...f.active, ...doneMembers(f)]).map((t) => t.id));
  const inFamily = idsIn(ownFamilies);
  const here = (item: { repo: string | null; thread_id: string | null }) =>
    item.repo === name || (item.thread_id !== null && inFamily.has(item.thread_id));

  const active: ActiveSessions = {
    generated_at: NOW, waiting: waiting.filter(here), running: running.filter(here), resting: resting.filter(here),
    snoozed: snoozed.filter(here), families: ownFamilies, outcomes: outcomes.filter((o) => o.repo === name),
  };
  active.families = ownFamilies.filter((f) => isFamilyActive(f, active));

  const busy = new Set([...active.waiting, ...active.running, ...active.resting, ...active.snoozed].map((i) => i.thread_id));
  const inActive = idsIn(active.families);
  const threads = own.filter((t) => !inActive.has(t.id) && (t.pinned || busy.has(t.id)));
  const { inbox, working, resting: rests, pinned, snoozed: later } = groupSessions(active, threads);
  const shown = new Set([...[...inbox, ...working, ...rests, ...pinned].map((entry) => entry.key), ...later.map((item) => item.thread_id)]);
  return {
    ...active,
    repo: summary,
    threads,
    archive: own
      .filter((t) => !shown.has(t.id) && !inFamily.has(t.id))
      .map((t) => ({ thread: t, family: families.find((f) => f.parent === t) ?? null })),
    branches: branches[name] ?? [],
    deploy: deploys[name] ?? null,
    live_page: livePageCount(name),
    // One that the bot does not know any more, only what was done in it.
    settings: name === BLANK_REPO ? null : settings(),
    about: name === BLANK_REPO ? null : { by_hand: name === "harbor", can_hide: name !== "kettle" },
    voice: true,
    files: fileKinds,
  };
}

export const threads = [mainThread, oddThread];
export { MAIN_THREAD, ODD_THREAD };
