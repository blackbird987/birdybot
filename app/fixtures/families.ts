import type { LiveSession, ParentLink, ThreadState, ThreadSummary } from "../contract";
import { daysAgo, fakeId, hoursAgo, minutesAgo } from "./build";

/** The parents. The first one asks a question, see `waiting.ts`. */
export const BOOKLET = { thread_id: fakeId(307), title: "Yearly booklet", repo: "tide-tables" };
export const MOSS_PAGES = { thread_id: fakeId(5000), title: "One page for every moss", repo: "moss-atlas" };
export const SIGNS = { thread_id: fakeId(430), title: "New signs on the quay", repo: "harbor" };

type Parent = Omit<ParentLink, "link" | "round">;

export const spawned = (parent: Parent, round: number): ParentLink => ({ ...parent, link: "spawn", round });
export const branched = (parent: Parent): ParentLink => ({ ...parent, link: "branch", round: null });

export const thread = (
  n: number, repo: string, title: string, state: ThreadState, lastLine: string, last: number,
  more: Partial<Pick<ThreadSummary, "pinned" | "pinned_at" | "parent">> = {},
): ThreadSummary => ({
  id: fakeId(n), title, repo, state, last_line: lastLine, last_activity_at: last,
  pinned: false, pinned_at: null, target: `q-${n}`, parent: null, ...more,
});

/** Its page holds an answer with everything an answer can hold. */
export const ANSWER_THREAD = fakeId(423);

const STATIONS = ["Westkade", "Zandplaat", "Oude Sluis", "Noorderhoofd", "Lange Pier", "Vuurbaken"];

const bookletPages: [repo: string, title: string][] = [
  ...STATIONS.map((s): [string, string] => ["tide-tables", `Tables for ${s}`]),
  ["tide-tables", "Moon phases per month"],
  ["tide-tables", "Explain high and low water in one page"],
  ["tide-tables", "Check the holidays of 2027"],
  ["harbor", "Berth numbers on the harbour map"],
  ["harbor", "Opening hours of the locks"],
  ["harbor", "Phone numbers, checked by calling the page"],
  ["harbor", "Mooring fees in one table"],
  ["paper-lantern", "A cover that folds"],
  ["paper-lantern", "Paper weights and what they cost"],
  ["tide-tables", "Leave out the station that closed"],
  ["tide-tables", "Summer time, said once and clearly"],
  ["tide-tables", "Print test on one page"],
  ["harbor", "Map without the old crane"],
  ["harbor", "Bridge heights at low water"],
  ["paper-lantern", "Order form on the last page"],
  ["paper-lantern", "Price for 500 and for 1000"],
  ["paper-lantern", "Ship to the harbour office"],
];

/** Split off, then it started a helper of its own. That one's round is not a round of the booklet. */
const PAGE_COLOUR = { thread_id: fakeId(424), title: "Colour of the page numbers", repo: "tide-tables" };

const booklet: ThreadSummary[] = [
  thread(420, "paper-lantern", "Print file for the booklet", "running", "Laying out page 31 of 48", minutesAgo(3), { parent: spawned(BOOKLET, 2) }),
  thread(421, "harbor", "Berth table for the booklet", "running", "Comparing 64 berths with the map", minutesAgo(2), { parent: spawned(BOOKLET, 2) }),
  thread(422, "paper-lantern", "Cover photo in print quality", "failed", "The photo is too small to print, and there is no larger one.", minutesAgo(38), { parent: spawned(BOOKLET, 2) }),
  thread(423, "tide-tables", "Page numbers in the booklet", "completed", "Every page has its number again.", minutesAgo(47), { parent: spawned(BOOKLET, 2) }),
  thread(424, "tide-tables", PAGE_COLOUR.title, "completed", "Grey, at 70 percent.", minutesAgo(33), { pinned: true, pinned_at: daysAgo(3), parent: branched({ thread_id: ANSWER_THREAD, title: "Page numbers in the booklet", repo: "tide-tables" }) }),
  thread(425, "paper-lantern", "Test print in grey", "queued", "Waits for a free place", minutesAgo(1), { parent: spawned(PAGE_COLOUR, 2) }),
  ...bookletPages.map(([repo, title], n) =>
    thread(600 + n, repo, title, "completed", "Done, and in the booklet.", hoursAgo(n < 15 ? 26 + n / 3 : 2 + n / 5), {
      parent: spawned(BOOKLET, n < 15 ? 1 : 2),
    })),
];

const MOSSES = ["Star moss", "Feather moss", "Cord moss", "Fork moss", "Cushion moss", "Silver moss", "Swan's-neck moss", "Tree moss", "Bog moss", "Apple moss"];
const MOSS_REPOS = ["moss-atlas", "moss-atlas", "moss-atlas", "copper-fox", "moss-atlas", "kettle", "moss-atlas", "copper-fox", "harbor", "moss-atlas", "paper-lantern"];

/** As big as the biggest real family. */
const mossPages: ThreadSummary[] = Array.from({ length: 290 }, (_, n) => {
  const round = 1 + Math.floor(n / 24);
  const state: ThreadState = n >= 287 ? "running" : n === 262 || n === 280 ? "failed" : "completed";
  const line = { running: "Writing the page", failed: "No photo with a free licence", completed: "The page is on the site." }[state];
  return thread(5001 + n, MOSS_REPOS[n % MOSS_REPOS.length]!, `${MOSSES[n % MOSSES.length]}, page ${n + 1}`, state, line,
    state === "running" ? minutesAgo(290 - n) : hoursAgo((290 - n) / 5), { parent: spawned(MOSS_PAGES, round) });
});

const signs: ThreadSummary[] = [
  thread(431, "harbor", "Signs for berths 1 to 20", "completed", "Twenty signs, ready to print.", daysAgo(5), { parent: spawned(SIGNS, 1) }),
  thread(432, "harbor", "Signs for berths 21 to 40", "completed", "Twenty signs, ready to print.", daysAgo(5), { parent: spawned(SIGNS, 1) }),
  thread(433, "kettle", "Icon for hot drinks", "completed", "One icon, in three sizes.", daysAgo(5.2), { parent: spawned(SIGNS, 1) }),
  thread(434, "harbor", "Signs in German", "closed", "Split off, then not needed.", daysAgo(4.5), { parent: branched(SIGNS) }),
];

/** Every made-up member, but for the two that have a page of their own elsewhere. */
export const members: ThreadSummary[] = [...booklet, ...mossPages, ...signs];

export const parents: ThreadSummary[] = [
  thread(5000, "moss-atlas", MOSS_PAGES.title, "resting", "Wave 13 is out: the last two pages and three checks.", minutesAgo(4)),
  thread(430, "harbor", SIGNS.title, "completed", "All signs are at the printer.", daysAgo(4)),
];

const live = (
  n: number, headline: string, activity: string, started: number, context: number | null, state: LiveSession["state"] = "running",
): LiveSession => {
  const { id, repo, title } = members.find((t) => t.id === fakeId(n))!;
  return { instance_id: `t-${n}`, thread_id: id, repo, title, headline, activity, started_at: started, context_pct: context, state };
};

export const liveMembers: LiveSession[] = [
  live(420, "Laying out the booklet", "Laying out page 31 of 48", minutesAgo(16), 37),
  live(421, "Making the berth table", "Comparing 64 berths with the map", minutesAgo(9), 22),
  live(425, "Printing one page in grey", "Waits for a free place", minutesAgo(1), null, "queued"),
  live(5288, "Writing a moss page", "Reading the field notes", minutesAgo(7), 12),
  live(5289, "Writing a moss page", "Choosing a photo", minutesAgo(6), 14),
  live(5290, "Writing a moss page", "Drawing the map", minutesAgo(5), 9),
];
