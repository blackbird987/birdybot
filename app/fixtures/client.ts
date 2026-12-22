import type { ThreadResponse, ThreadSummary } from "../contract";
import type { AppData } from "../src/lib/data";
import { choices, LOG_STARTED, NOW, recorder } from "./build";
import { busyHome, emptyHome, OLD_THREAD, summaries, threads } from "./home";

/** A short made-up exchange, so every row on the home screen leads somewhere. */
function shortThread(summary: ThreadSummary): ThreadResponse {
  const live = busyHome.running.find((s) => s.thread_id === summary.id) ?? null;
  const old = summary.id === OLD_THREAD;
  const minutes = (NOW - summary.last_activity_at) / 60;
  const r = recorder(summary.id, 46_000);
  if (!old) {
    const begin = live ? (NOW - live.started_at) / 60 : minutes + 6;
    r.add(begin, "inbound", summary.title, {}, { actor: "owner", source: "user_message", msg: 1 });
    r.add(begin, "progress", "Thinking", { state: "started" }, { msg: 2 });
    if (!live) {
      const failed = summary.state === "failed";
      r.add(minutes, "progress", "", { state: failed ? "failed" : "finished" }, { msg: 2, run: "q-990" });
      const kind = busyHome.waiting.find((w) => w.thread_id === summary.id)?.kind;
      r.add(minutes, "result", summary.last_line, {
        buttons: kind === "choice_pick" ? [choices("q-990", "The first", "The second")] : [],
        status: failed ? "failed" : "completed", origin: "direct", mode: "explore",
        result_file: "q-990.md", meta: { Cost: "$0.3000", Duration: "6m 00s" },
      }, { msg: 3, run: "q-990" });
      if (kind === "merge_held") {
        r.add(minutes, "message", "**Merge held.** The branch is ready, review and tests passed.", {
          mention: true,
          buttons: [[{ label: "Merge", data: "merge:q-990" }, { label: "Discard", data: "discard:q-990" }]],
        }, { msg: 4 });
      }
    }
  }
  const latest = r.events.at(-1)?.id ?? 46_000;
  return {
    thread: summary, events: r.events, next_after: latest, has_more: false, has_earlier: false,
    latest_id: latest, log_started_at: old ? LOG_STARTED : null, live,
  };
}

/** The sample data behind the interface a server client will have. */
export const fixtureData: AppData = {
  now: () => NOW,
  home: async (sample) => (sample === "empty" ? emptyHome : busyHome),
  async thread(id, request) {
    const summary = summaries.find((t) => t.id === id);
    const full = threads.find((t) => t.thread.id === id) ?? (summary && shortThread(summary));
    if (!full) return null;

    const { limit = 100 } = request;
    const { after, before } = { after: undefined, before: undefined, ...request };
    const inRange = full.events.filter((e) => e.id > (after ?? 0) && e.id < (before ?? Infinity));
    const events = after === undefined ? inRange.slice(-limit) : inRange.slice(0, limit);
    const first = events[0]?.id ?? before ?? Infinity;
    const last = events.at(-1)?.id ?? after ?? 0;
    return {
      ...full,
      events,
      next_after: after !== undefined && events.length === limit ? last : full.latest_id,
      has_more: full.events.some((e) => e.id > last && last > 0),
      has_earlier: full.events.some((e) => e.id < first),
    };
  },
};
