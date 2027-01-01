import type { MoreAction, PictureInfo, RestingItem, SnoozedItem, ThreadActions, ThreadResponse, ThreadSummary, WaitingItem } from "../contract";
import type { AppData } from "../src/lib/data";
import { roundIn } from "../src/lib/sessions";
import { accounts } from "./accounts";
import { botSettings } from "./bot-settings";
import { answerEvents } from "./answer-thread";
import { choices, fakeId, fileKinds, LOG_STARTED, NO_ACTIONS, NOW, recorder } from "./build";
import { devices } from "./devices";
import { ANSWER_THREAD, members } from "./families";
import { busyHome, doneMembers, emptyHome, familyOf, OLD_THREAD, repoPage, summaries, threads } from "./home";
import { livePage, livePageCount, liveRow } from "./live";
import { older, olderPicture } from "./older";
import { sketch } from "./pictures";
import { projectFolders } from "./projects";
import { searchIn } from "./search";
import { settings } from "./settings";

/** The one button that goes on with what waits. */
const NEXT_STEP: { [kind: string]: MoreAction } = {
  failed_run: "retry", chain_paused: "continue", resume_parent: "resume", merge_failed: "resolve",
};

function canDo(item: WaitingItem | null, resting: RestingItem | null, runs: boolean): ThreadActions["can"] {
  if (runs) return { branch: "q-990" };
  if (item?.kind === "start_pick") return { branch: "q-990", start_now: "u-7", queue: "u-7", stop_waiting: "u-7" };
  if (resting) return { branch: "q-990", ...Object.fromEntries(resting.can.map((action) => [action, resting.id])) };
  const step = item && NEXT_STEP[item.kind];
  return { branch: "q-990", close: "q-990", ...(step && { [step]: "q-990" }) };
}

const itemOf = ({ until: _until, when_short: _short, ...item }: SnoozedItem): WaitingItem => item;

/** A short made-up exchange, so every row on every screen leads somewhere. */
function shortThread(summary: ThreadSummary): ThreadResponse {
  const live = busyHome.running.find((s) => s.thread_id === summary.id) ?? null;
  const old = summary.id === OLD_THREAD;
  const put = busyHome.snoozed.find((s) => s.thread_id === summary.id);
  const item = (!live && busyHome.waiting.find((w) => w.thread_id === summary.id)) || (put ? itemOf(put) : null);
  const resting = busyHome.resting.find((r) => r.thread_id === summary.id) ?? null;
  const actions: ThreadActions = {
    ...NO_ACTIONS,
    stop: live && live.state !== "queued" ? live.instance_id : null,
    later: put ? { until: put.until, when_short: put.when_short } : item ? { until: null, when_short: false } : null,
    can: canDo(item, resting, live !== null),
    // The moss pages work on, so only this one has any to close along with it.
    started: members
      .filter(({ parent, state }) => parent?.link === "spawn" && parent.thread_id === summary.id && state === "completed")
      .map(({ id, title, repo }) => ({ thread: id, target: "q-990", title, repo })),
    open: item?.kind === "open_items" ? ["Which price per metre?", "The last day of the season"] : [],
    answers: live ? {} : { [fakeId(3)]: "q-990" },
  };
  const minutes = (NOW - summary.last_activity_at) / 60;
  const r = recorder(summary.id, 46_000);
  if (!old) {
    const begin = live ? (NOW - live.started_at) / 60 : minutes + 6;
    if (summary.parent?.link === "spawn") {
      r.add(begin, "inbound", `${summary.title}. Say what you did in one line.`, { prompt: true }, { actor: "system", source: "spawn" });
    } else {
      r.add(begin, "inbound", summary.title, {}, { actor: "owner", source: "user_message", msg: 1 });
    }
    r.add(begin, "progress", "Thinking", { state: "started" }, { msg: 2 });
    if (!live) {
      const failed = summary.state === "failed";
      r.add(minutes, "progress", "", { state: failed ? "failed" : "finished" }, { msg: 2, run: "q-990" });
      const kind = item?.kind;
      r.add(minutes, "result", summary.last_line, {
        buttons: kind === "choice_pick" ? [choices("q-990", "The first", "The second")] : [],
        status: failed ? "failed" : "completed", origin: "direct", mode: "explore",
        result_file: "q-990.md", meta: { Cost: "$0.3000", Duration: "6m 00s" },
      }, { msg: 3, run: "q-990" });
      if (kind === "merge_held") {
        actions.branch = { instance_id: "q-990", name: "work/q-990", into: "main", busy: false };
        r.add(minutes, "message", "**Merge held.** The branch is ready, review and tests passed.", {
          mention: true,
          buttons: [[{ label: "Merge", data: "merge:q-990" }, { label: "Discard", data: "discard:q-990" }]],
        }, { msg: 4 });
      }
    }
  }
  const events = summary.id === ANSWER_THREAD ? answerEvents : r.events;
  const latest = events.at(-1)?.id ?? 46_000;
  return {
    thread: summary, events, next_after: latest, has_more: false, has_earlier: false,
    latest_id: latest, log_started_at: old ? LOG_STARTED : null, live, actions,
    resting, item,
    family: null, waiting: [], interrupt: null, live_page: false, voice: true, files: fileKinds, settings: settings(),
    suggested: summary.id === ANSWER_THREAD ? { id: "sug-t-962", text: "Go, and print 40 of them" } : null,
  };
}

/** One page of a list. The cursor is the place to go on from. */
function pageOf<T>(all: readonly T[], cursor: string | null | undefined, size: number) {
  const start = Number(cursor ?? 0);
  const end = start + size;
  return { items: all.slice(start, end), cursor: end < all.length ? String(end) : null };
}

const ARCHIVE_PAGE = 20;
const FAMILY_PAGE = 30;
const LATEST = 5;

/** The sample data behind the interface the real client has. */
export const fixtureData: AppData = {
  every: null,
  now: () => NOW,
  home: async (sample) => (sample === "empty" ? emptyHome : busyHome),
  async repo(name) {
    const page = repoPage(name);
    if (!page) return null;
    const { items, cursor } = pageOf(page.archive, null, ARCHIVE_PAGE);
    return { ...page, archive: { count: page.archive.length, entries: items, cursor } };
  },
  async archive(name, from) {
    const page = repoPage(name);
    if (!page) return null;
    const { items, cursor } = pageOf(page.archive, from, ARCHIVE_PAGE);
    return { entries: items, cursor };
  },
  async latest(name) {
    const page = repoPage(name);
    if (!page) return null;
    const active = new Set([...page.waiting, ...page.running, ...page.resting, ...page.snoozed].map((item) => item.thread_id));
    const rows = summaries
      .filter((t) => t.repo === name && !t.pinned && (active.has(t.id) || t.parent?.link !== "spawn" || t.parent.repo !== name))
      .sort((a, b) => b.last_activity_at - a.last_activity_at);
    return { threads: rows.filter((t, at) => at < LATEST || active.has(t.id)) };
  },
  livePage: async (name) => (repoPage(name) ? livePage(name) : null),
  liveRow: async (name, place) => liveRow(name, place),
  devices: async () => devices,
  accounts: async () => accounts,
  settings: async () => botSettings,
  folders: async () => projectFolders,
  older: async (id, request) => older(id, request),
  search: async (request) => searchIn(threads, request),
  async picture(threadId, { event, at }) {
    if (typeof event === "string") return sketch(olderPicture(threadId, event, at));
    const events = threads.find((t) => t.thread.id === threadId)?.events ?? [];
    const { pictures } = (events.find((e) => e.id === event)?.data ?? {}) as { pictures?: PictureInfo[] };
    return sketch(pictures?.find((p) => p.at === at));
  },
  file: async () => new Blob(["day,hour,level\n2026-10-25,02,1.84\n2026-10-25,02,1.79\n"], { type: "text/plain" }),
  page: () => Promise.reject(new Error("There is no bot here to get a page from")),
  async family(parentId, { round, cursor: from }) {
    const family = familyOf(parentId);
    if (!family || family.parent.id !== parentId) return null;
    const done = doneMembers(family).filter((t) => round === undefined || roundIn(family, t) === round);
    const { items, cursor } = pageOf(done, from, FAMILY_PAGE);
    return { members: items, cursor };
  },
  async thread(id, request) {
    const summary = summaries.find((t) => t.id === id);
    const full = threads.find((t) => t.thread.id === id) ?? (summary && shortThread(summary));
    if (!full) return null;

    const { limit = 100 } = request;
    const { after, before, around } = { after: undefined, before: undefined, around: undefined, ...request };
    if (around !== undefined && !full.events.some((e) => e.id === around)) return null;
    const inRange = full.events.filter((e) => e.id > (after ?? 0) && e.id < (before ?? Infinity));
    const middle = Math.max(0, inRange.findIndex((e) => e.id === around) - Math.floor(limit / 2));
    const events =
      around !== undefined ? inRange.slice(middle, middle + limit) : after === undefined ? inRange.slice(-limit) : inRange.slice(0, limit);
    const first = events[0]?.id ?? before ?? Infinity;
    const last = events.at(-1)?.id ?? after ?? 0;
    return {
      ...full,
      family: familyOf(id),
      live_page: livePageCount(full.thread.repo ?? "") !== null,
      events,
      next_after: (after ?? around) !== undefined && full.events.some((e) => e.id > last) ? last : full.latest_id,
      ...(around !== undefined && { around, later: full.events.filter((e) => e.id > last && events.some((on) => on.message_id === e.message_id)) }),
      has_more: full.events.some((e) => e.id > last && last > 0),
      has_earlier: full.events.some((e) => e.id < first),
    };
  },
};
