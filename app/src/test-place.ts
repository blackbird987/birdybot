import type { OlderMessage, OlderRequest, OlderResponse, ThreadEvent, ThreadRequest, ThreadResponse } from "../contract";
import { fakeId, LOG_STARTED, recorder } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { ANSWER_THREAD } from "../fixtures/families";
import type { AppData } from "./lib/data";

/*
 * One long conversation, half of it from before the log, and a bot that gives any page
 * of it. Every message says which one it is: "Old 7" and "Old 8" are a question and its
 * answer, and so are "Log 7" and "Log 8".
 */

export const oldId = (n: number): string => fakeId(7000 + n);

/** What the bot has. A test can add to it. */
export function conversation(old: number, log: number) {
  const messages: OlderMessage[] = Array.from({ length: old }, (_, n) => ({
    id: oldId(n + 1), at: LOG_STARTED - (old - n) * 600, from: n % 2 ? "session" : "owner", text: `Old ${n + 1}.`, pictures: [],
  }));
  const r = recorder(ANSWER_THREAD, 60_000);
  let count = 0;
  const says = () => {
    count += 1;
    const [text, rest] = [`Log ${count}.`, { msg: 9000 + count }];
    if (count % 2) r.add(5000 - count, "inbound", text, {}, { ...rest, actor: "owner", source: "user_message" });
    else r.add(5000 - count, "result", text, { status: "completed", origin: "direct", mode: "build", result_file: null, shape: "inline", meta: {} }, rest);
    return r.events.at(-1)!.id;
  };
  for (let n = 0; n < log; n += 1) says();
  return {
    messages, events: r.events, r, says,
    /** The event that says "Log n". */
    event: (n: number): number => r.events.find(({ body }) => body === `Log ${n}.`)!.id,
    /** Everything there is to read, from the first to the last. */
    all: () => [...messages.map(({ text }) => text), ...r.events.filter(({ kind }) => kind === "inbound" || kind === "result").map(({ body }) => body)],
  };
}
export type Conversation = ReturnType<typeof conversation>;

export type Asked = { thread: ThreadRequest } | { older: OlderRequest };

/** `size`: how many messages a page from before the log has. */
export function bot(of: Conversation, { size = 10, page = 0 } = {}) {
  const state = {
    asked: [] as Asked[],
    /** What a bot from before this does not know. */
    knowsPlaces: true,
    olderHere: undefined as boolean | undefined,
    down: false,
    hole: false,
  };
  async function thread(id: string, request: ThreadRequest): Promise<ThreadResponse | null> {
    state.asked.push({ thread: request });
    const whole = await fixtureData.thread(id, {});
    if (state.down) throw new Error("down");
    if (id !== ANSWER_THREAD || !whole) return whole;
    const all = of.events;
    const limit = page || (request.limit ?? 100);
    const { after, before, around } = { after: undefined, before: undefined, around: undefined, ...(state.knowsPlaces ? request : {}) };
    if (around !== undefined && !all.some((event) => event.id === around)) return null;
    let events = all.filter((event) => event.id > (after ?? 0) && event.id < (before ?? Infinity));
    if (around !== undefined) {
      const start = Math.max(0, events.findIndex((event) => event.id === around) - Math.floor(limit / 2));
      events = events.slice(start, start + limit);
    } else events = after === undefined ? events.slice(-limit) : events.slice(0, limit);
    const latest = all.at(-1)?.id ?? 0;
    const last = events.at(-1)?.id ?? after ?? 0;
    const more = all.some((event) => event.id > last);
    const about = new Set(events.map((event) => event.message_id));
    const later: ThreadEvent[] = all.filter((event) => event.id > last && about.has(event.message_id));
    return {
      ...whole, events, latest_id: latest, log_started_at: LOG_STARTED, suggested: null,
      next_after: (after ?? around) !== undefined && more ? last : latest,
      has_more: more,
      has_earlier: all.some((event) => event.id < (events[0]?.id ?? before ?? Infinity)),
      ...(around !== undefined && { around, later }),
      ...(state.olderHere !== undefined && { older_here: state.olderHere }),
    };
  }
  async function older(_id: string, request: OlderRequest): Promise<OlderResponse | null> {
    state.asked.push({ older: request });
    if (state.down) throw new Error("down");
    const { before, after, around } = { before: undefined, after: undefined, around: undefined, ...(state.knowsPlaces ? request : {}) };
    const all = of.messages;
    const at = (wanted: string) => all.findIndex(({ id }) => id === wanted);
    let from = Math.max(0, all.length - size);
    let to = all.length;
    if (around !== undefined) {
      if (at(around) < 0) return null;
      from = Math.max(0, at(around) - Math.floor(size / 2));
      to = Math.min(all.length, from + size);
    } else if (before !== undefined) [from, to] = [Math.max(0, at(before) - size), at(before)];
    else if (after !== undefined) [from, to] = [at(after) + 1, Math.min(all.length, at(after) + 1 + size)];
    const messages = all.slice(from, to);
    return {
      messages, cursor: from > 0 ? (messages[0]?.id ?? null) : null,
      ...(around !== undefined && { around }),
      ...((around ?? after) !== undefined && { after: to < all.length ? (messages.at(-1)?.id ?? null) : null, hole: to === all.length && state.hole }),
    };
  }
  const data: AppData = { ...fixtureData, every: { page: 1e6, thread: 1e6 }, thread, older };
  return { state, data };
}
