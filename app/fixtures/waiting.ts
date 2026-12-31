import type { ItemFact, Outcome, ProjectDeploy, RestingItem, SnoozedItem, WaitingItem } from "../contract";
import { daysAgo, fakeId, hoursAgo, minutesAgo, NOW } from "./build";
import { MOSS_PAGES } from "./families";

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
  ["start_pick", "moss-atlas", "Redraw all the maps", "Redraw the maps with the new colours", minutesAgo(14)],
  ["late_wait", "copper-fox", "Snow report at noon", "Read the snow report of noon", hoursAgo(2)],
  ["owner_wait", "kettle", "Parts for the new lid", "Tell me when the parts are in", hoursAgo(3)],
  ["deploy", "paper-lantern", "Shop pages", "1 commit since the last one", minutesAgo(25)],
  ["deploy", "tide-tables", "Tide pages", "2 commits since the last one", minutesAgo(5)],
  ["notice_ask", null, "A new device can open your app", "Kitchen tablet came in with a code from Phone. If that was not you, forget it under Devices and apps, and Phone as well.", minutesAgo(16)],
  ["notice_wrong", "tide-tables", "A schedule failed: Tides of the week", "The page with the figures did not load.", hoursAgo(9)],
  ["notice_wrong", null, "A monitor gets no data: Buoy 4", "No answer from the buoy.", hoursAgo(2)],
  ["notice_news", null, "The bot was away", "3 minutes, from 14:02. Everything that was running went on by itself.", hoursAgo(5)],
];

type Doing = Pick<WaitingItem, "actions" | "about" | "stamp" | "busy" | "opens" | "count">;
const fact = (what: ItemFact["what"], ...lines: string[]): ItemFact => ({ what, lines });
const does = (actions: WaitingItem["actions"], about: ItemFact[], stamp: string | null = null, busy = false): Doing =>
  ({ actions, about, stamp, busy, opens: null, count: 1 });
/** Something that the bot says itself. */
const says = (at: number, opens: WaitingItem["opens"] = null, count = 1): Doing => ({ ...does(["got_it"], [], `${at}`), opens, count });
const NOTHING_HERE = does([], []);

/** What can be done about them from here, by their place in `rows`. */
const doing: { [n: number]: Doing } = {
  0: does(["allow", "deny"], [fact("key", "SMS_GATEWAY_KEY"), fact("project", "kettle"), fact("reason", "To send a text when the water boils")]),
  1: does(["apply", "later"], [fact("commits", "Queue: the oldest message goes first", "Quieter notices at night")]),
  2: does(["run", "decline"], [fact("project", "moss-atlas"), fact("question", "Which map tiles are cached, and since when?")]),
  // Never run before, so its command has to be approved first.
  3: does(["approve"], [
    fact("command", "./deploy.sh --site berths --wait 60"), fact("changes", "Berth calendar", "Shorter berth names", "Fix the winter prices"),
  ], "5f1d0c2b7a9e4c36"),
  43: does(["deploy"], [
    fact("command", "make release", "systemctl --user restart lantern-shop"), fact("changes", "Gift card page"),
    fact("last_try", "Error: the shop did not answer within 30 seconds"),
  ], "b8e2a45d90c17f63"),
  44: does([], [fact("command", "./publish-tides.sh"), fact("changes", "Moon phase on the chart", "Larger numbers")], "03c9d7e6f2a81b54", true),
  45: says(45, { to: "devices", id: "" }),
  46: { ...says(46, { to: "repo", id: "tide-tables" }), actions: ["run_again", "got_it"] },
  47: says(47, null, 12),
  48: says(48),
};

/** A deploy that nothing waits for, as a project's own page has it. */
const whenever = (repo: string, label: string, act: WaitingItem["actions"][number], about: ItemFact[], stamp: string): WaitingItem => ({
  ...does([act], about, stamp),
  kind: "deploy", key: `deploy:${repo}:`, repo, thread_id: null, title: label, detail: "", since: null, back_at: null, target: null, hidden: false,
});

/** How each project goes out. One that is not in here has no command for it. */
export const deploys: { [repo: string]: ProjectDeploy } = {
  kettle: {
    bot: false, label: "Restart",
    item: whenever("kettle", "Restart", "deploy", [
      fact("command", "make firmware && systemctl --user restart kettle-hub"), fact("folder", "~/kettle/hub"),
      fact("working", "Boil curve per litre", "Quieter lid"),
    ], "2f7b90c4d1e8a635"),
    last: { ok: true, text: "", output: ["Built hub 2.4.1", "Restarted kettle-hub"], at: hoursAgo(5) },
  },
  "copper-fox": {
    bot: false, label: "Deploy",
    item: whenever("copper-fox", "Deploy", "approve", [fact("command", "./put-online.sh --all-maps")], "90ad3e5c7b1f2468"),
    last: { ok: false, text: "exit 1: no space left for the winter maps", output: ["Copying 412 maps", "exit 1: no space left for the winter maps"], at: hoursAgo(2) },
  },
  harbor: { bot: false, label: "Deploy", item: null, last: null },
  "orchard-cam": { bot: true, label: "Restart", item: null, last: null },
};

const NO_THREAD = new Set(["update_ready", "account", "deploy", "peer_run_once", "notice_ask", "notice_wrong", "notice_news"]);

/** What waits on the made-up owner: every known kind, and one that is not. */
export const waiting: WaitingItem[] = rows.map(([kind, repo, title, detail, since], n) => ({
  kind,
  key: `${kind}:${n}`,
  repo,
  thread_id: NO_THREAD.has(kind) ? null : fakeId(300 + n),
  title,
  detail,
  since,
  back_at: null,
  target: NO_THREAD.has(kind) ? null : `q-${300 + n}`,
  hidden: repo === "orchard-cam",
  ...(doing[n] ?? NOTHING_HERE),
}));

const rest = (
  n: number, repo: string, title: string, why: RestingItem["why"], what: string, since: number, until: number | null,
  can: RestingItem["can"] = ["start_now", "stop_waiting"], count = 0,
): RestingItem => ({ id: `w-${n}`, thread_id: fakeId(n), repo, title, why, what, since, until, count, can });

/** They go on by themselves, each for another reason. */
export const resting: RestingItem[] = [
  rest(380, "tide-tables", "Tides of the new year", "wake", "the yearly figures should be out", hoursAgo(2), NOW + 1.5 * 3600),
  rest(381, "harbor", "Full test of the crane log", "watch", "Crane log test, 45%", minutesAgo(12), null),
  rest(382, "moss-atlas", "Names for the last twelve mosses", "usage", "Look up the last twelve names", minutesAgo(48), NOW + 2.2 * 3600),
  rest(383, "copper-fox", "Weekly check of the trails", "brake", "Check which trails are closed", hoursAgo(5), NOW + 2.6 * 86400),
  // Its family works, so it is not under Waiting.
  rest(5000, "moss-atlas", MOSS_PAGES.title, "others", "", minutesAgo(4), null, [], 3),
  rest(384, "kettle", "Shorter manual", "restart", "Make the manual one page", minutesAgo(1), null, []),
];

/** Put off, the first to come back first. */
export const snoozed: SnoozedItem[] = [
  {
    kind: "question", key: "question:snoozed", repo: "harbor", thread_id: fakeId(390),
    title: "Harbour sign in two languages", detail: "Which language goes on top?",
    since: hoursAgo(5), back_at: null, target: "q-390", hidden: false, ...NOTHING_HERE, until: NOW + 3 * 3600, when_short: false,
  },
  {
    kind: "your_turn", key: "your_turn:snoozed", repo: "kettle", thread_id: fakeId(391),
    title: "Reminder for a new filter", detail: "Answered with two designs",
    since: daysAgo(1), back_at: null, target: "q-391", hidden: false, ...NOTHING_HERE, until: NOW + 14 * 86400, when_short: true,
  },
];

/** What was started here and is over by now. */
export const outcomes: Outcome[] = [
  {
    key: "deploy:moss-atlas:41c9", repo: "moss-atlas", title: "moss-atlas", ok: true, at: minutesAgo(3),
    text: "Deployed. The health check passed.",
  },
  {
    key: "deploy:43", repo: "paper-lantern", title: "paper-lantern", ok: false, at: minutesAgo(6),
    text: "Error: the shop did not answer within 30 seconds",
  },
];
