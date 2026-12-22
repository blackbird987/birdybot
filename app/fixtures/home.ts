import type { HomeResponse, LiveSession, RepoSummary, ThreadState, ThreadSummary, WaitingItem } from "../contract";
import { daysAgo, fakeId, hoursAgo, minutesAgo, NOW, threadUrl } from "./build";
import { MAIN_THREAD, mainThread } from "./main-thread";
import { ODD_THREAD, oddThread } from "./odd-thread";

/** Older than the recording: its page has no events at all. */
export const OLD_THREAD = fakeId(399);

type Row = [kind: string, repo: string | null, title: string, detail: string, since: number | null];

const rows: Row[] = [
  ["secret_request", "kettle", "Boil alerts by text message", "Asks for SMS_GATEWAY_KEY", minutesAgo(18)],
  ["update_ready", null, "2 new commits", "Queue order, quieter notices", hoursAgo(3)],
  ["peer_run_once", "moss-atlas", "Question from the other machine", "Which map tiles are cached?", minutesAgo(41)],
  ["deploy", "harbor", "Berth calendar", "3 commits since the last one", hoursAgo(2)],
  ["account", null, "second", "Signed out since this morning", hoursAgo(6)],
  ["choice_pick", "copper-fox", "Trail names on the map", "Short names, full names, or both?", minutesAgo(9)],
  ["choice_pick", "harbor", "Double bookings in July", "Refuse the second, or put it on a waiting list?", minutesAgo(52)],
  ["question", "tide-tables", "Yearly booklet", "Should the booklet get the new station too?", hoursAgo(1)],
  ["question", "moss-atlas", "Photo licences", "May the 2019 photos be shown in public?", hoursAgo(5)],
  ["question", "kettle", "Descale reminder", "Every 60 or every 90 days?", hoursAgo(20)],
  ["chain_paused", "harbor", "Crane schedule import", "Needs your answer: two files share a date", hoursAgo(4)],
  ["chain_paused", "copper-fox", "Night colours", "A step failed: the contrast check", hoursAgo(9)],
  ["resume_parent", "moss-atlas", "Atlas rebuild", "All 4 helpers are done", minutesAgo(33)],
  ["merge_failed", "harbor", "Quay lights dashboard", "Conflict in lights/schedule.py", hoursAgo(7)],
  ["merge_held", "tide-tables", "Storm warnings page", "You asked to look first", hoursAgo(2)],
  ["merge_held", "paper-lantern", "Gift cards", "Changes stored orders", daysAgo(1)],
  ["failed_run", "copper-fox", "Import winter trails", "Ran out of memory after 14 minutes", minutesAgo(27)],
  ["failed_run", "kettle", "Firmware 2.4 notes", "The page did not load", hoursAgo(8)],
  ["failed_run", "moss-atlas", "Species list, letter Q to S", "Usage limit reached", hoursAgo(11)],
  ["manual_recovery", "harbor", "Mooring fees 2027", "Unsaved work left after a restart", hoursAgo(13)],
  ["ready_to_merge", "tide-tables", "Faster start page", "Review and tests passed", hoursAgo(3)],
  ["ready_to_merge", "harbor", "Berth search by length", "Review and tests passed", hoursAgo(6)],
  ["ready_to_merge", "paper-lantern", "Lantern size guide", "Review and tests passed", hoursAgo(10)],
  ["ready_to_merge", "copper-fox", "Smaller map download", "Review and tests passed", daysAgo(1)],
  ["ready_to_merge", "kettle", "Quiet hours for the whistle", "Review and tests passed", daysAgo(2)],
  ["open_items", "harbor", "Winter storage list", "2 open: price per metre, end date", daysAgo(1)],
  ["open_items", "moss-atlas", "Moss names in Dutch", "1 open: who checks the names?", daysAgo(2)],
  ["open_items", "paper-lantern", "Spring newsletter", "3 open", daysAgo(3)],
  ["decided_away", "tide-tables", "Old station names", "Kept the old names as aliases", hoursAgo(7)],
  ["decided_away", "copper-fox", "Trail difficulty", "Merged with three levels instead of five", hoursAgo(8)],
  ["your_turn", "harbor", "Which cranes are out of service", "Answered, 2 cranes", hoursAgo(1)],
  ["your_turn", "tide-tables", "Moon phase on the chart", "Answered with a sketch", hoursAgo(4)],
  ["your_turn", "paper-lantern", "Returns in December", "Answered, 11 returns", hoursAgo(12)],
  ["your_turn", "moss-atlas", "Compare two map styles", "Answered with two pictures", hoursAgo(19)],
  ["your_turn", "copper-fox", "Why the fox page is slow, and what the visitors on old phones notice of it", "Answered: one picture of 9 MB", daysAgo(1)],
  ["your_turn", "kettle", "Water hardness table", "Answered", daysAgo(2)],
  ["your_turn", "harbor", "Ferry times in spring", "Answered", daysAgo(4)],
  ["your_turn", "paper-lantern", "Candle or bulb", "Answered", daysAgo(9)],
  ["your_turn", "orchard-cam", "Count the apples", "Answered: 212 on camera 2", daysAgo(16)],
  // A kind a later bot could send.
  ["calendar_conflict", "harbor", "Two inspections on one morning", "Friday 9:00", minutesAgo(48)],
];

const NO_THREAD = new Set(["update_ready", "account"]);

const waiting: WaitingItem[] = rows.map(([kind, repo, title, detail, since], n) => ({
  kind,
  key: `${kind}:${n}`,
  repo,
  thread_id: NO_THREAD.has(kind) ? null : fakeId(300 + n),
  title,
  detail,
  since,
  hidden: repo === "orchard-cam",
}));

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
];

const repo = (name: string, description: string, last: number | null, hidden = false): RepoSummary => ({
  name,
  description,
  hidden,
  running: running.filter((s) => s.repo === name).length,
  waiting: waiting.filter((w) => w.repo === name).length,
  last_activity_at: last,
});

const thread = (
  n: number, repoName: string, title: string, state: ThreadState, lastLine: string, last: number,
): ThreadSummary => ({
  id: fakeId(n), title, repo: repoName, state, last_line: lastLine, last_activity_at: last,
  discord_url: threadUrl(fakeId(n)),
});

/** Every thread a link can lead to, newest first. */
export const summaries: ThreadSummary[] = [
  mainThread.thread,
  thread(401, "harbor", "Berth calendar for phones", "running", "Making the calendar fit a small screen", minutesAgo(1)),
  thread(402, "moss-atlas", "Where the north slope photos went", "running", "I have the folder list, now comparing it with the backup.", minutesAgo(9)),
  thread(410, "kettle", "Lid sensor reads open", "completed", "Fixed: the sensor is read twice now, 50 ms apart.", minutesAgo(26)),
  thread(411, "paper-lantern", "Shipping prices for islands", "completed", "Merged. Six islands have their own price.", hoursAgo(1)),
  ...waiting
    .filter((w) => w.thread_id !== null)
    .map((w): ThreadSummary => ({
      id: w.thread_id!,
      title: w.title,
      repo: w.repo ?? "",
      state: w.kind === "failed_run" ? "failed" : "waiting",
      last_line: w.detail,
      last_activity_at: w.since ?? NOW,
      discord_url: threadUrl(w.thread_id!),
    })),
  oddThread.thread,
  thread(412, "tide-tables", "Station photos", "completed", "All six photos are on the site.", hoursAgo(15)),
  thread(413, "copper-fox", "Fox sightings feed", "closed", "Thread closed after the merge.", hoursAgo(26)),
  thread(414, "harbor", "Try a map without labels", "killed", "Stopped halfway, nothing was kept.", daysAgo(2)),
  { ...thread(399, "tide-tables", "First sketch of the tide chart", "closed", "A thread from before the recording.", daysAgo(11)), id: OLD_THREAD },
].sort((a, b) => b.last_activity_at - a.last_activity_at);

const repos: RepoSummary[] = [
  repo("tide-tables", "High and low water for six stations, as charts and as a yearly booklet.", minutesAgo(1)),
  repo("harbor", "Berths, cranes and mooring fees for a small harbour.", minutesAgo(1)),
  repo("moss-atlas", "A field guide to mosses with maps and photos.", minutesAgo(9)),
  repo("kettle", "Firmware and app for a kettle that knows when to stop.", minutesAgo(26)),
  repo("copper-fox", "Trail maps for walkers, made to work offline.", minutesAgo(9)),
  repo("paper-lantern", "Web shop for handmade paper lanterns.", hoursAgo(1)),
  repo("orchard-cam", "Counts apples on two cameras.", daysAgo(16), true),
];

export const busyHome: HomeResponse = {
  generated_at: NOW,
  waiting,
  running,
  usage: [
    {
      label: "main", state: "ok",
      session_pct: 46, session_resets_at: NOW + 2.2 * 3600,
      week_pct: 78, week_resets_at: NOW + 2.6 * 86400,
      scoped: [{ name: "Largest model", pct: 91, resets_at: NOW + 2.6 * 86400 }],
      fetched_at: minutesAgo(3), stale: false,
    },
    {
      label: "second", state: "signed_out",
      session_pct: null, session_resets_at: null,
      week_pct: 23, week_resets_at: NOW + 4.1 * 86400,
      scoped: [], fetched_at: hoursAgo(6), stale: true,
    },
  ],
  repos,
  // A hidden repo keeps its place among what waits, but not in this list.
  recent: summaries.filter((t) => !repos.some((r) => r.hidden && r.name === t.repo)),
};

export const emptyHome: HomeResponse = {
  generated_at: NOW,
  waiting: [],
  running: [],
  usage: [],
  repos: [],
  recent: [],
};

export const threads = [mainThread, oddThread];
export { MAIN_THREAD, ODD_THREAD };
