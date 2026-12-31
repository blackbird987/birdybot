import type { OlderMessage, OlderRequest, OlderResponse, ThreadEvent, ThreadRequest, ThreadResponse } from "../../contract";
import { foldThread, type LineItem, settleRuns, unfolded, type ViewItem } from "./fold";
import { olderItems } from "./older";
import type { Place } from "./router";

/*
 * A piece of a conversation around something that was said, away from its newest.
 * It can begin in what was said before the log and end in the log. It grows at both
 * ends, and once it touches the newest page it becomes the ordinary conversation.
 */

/** What was said before the log. */
export interface OldPart {
  messages: OlderMessage[];
  /** For the page before. Null when these are the first. */
  cursor: string | null;
  /** Something can be missing at its end. */
  hole: boolean;
}

export interface Piece {
  old: (OldPart & {
    /** For the page after. Null when the log begins there. */
    after: string | null;
  }) | null;
  log: {
    events: ThreadEvent[];
    /** What happened later to something in `events`. */
    later: ThreadEvent[];
    has_earlier: boolean;
    /** Up to where everything is here. */
    reach: number;
    linked: { [thread: string]: string };
  } | null;
  /** The newest event of the thread when it was read. */
  read: number;
}

/** A question for more of it: to the log, or to what was said before that. */
export type More = { log: ThreadRequest; old?: never } | { old: OlderRequest; log?: never };

const byId = (events: readonly ThreadEvent[]): ThreadEvent[] =>
  [...new Map(events.map((event) => [event.id, event])).values()].sort((a, b) => a.id - b.id);

const logPart = (page: ThreadResponse): NonNullable<Piece["log"]> => ({
  events: page.events, later: page.later ?? [], has_earlier: page.has_earlier, reach: page.next_after, linked: page.linked ?? {},
});

/** Null when the bot does not know of places: it gave the newest page. */
export function pieceOfLog(page: ThreadResponse): Piece | null {
  return page.around === undefined ? null : { old: null, log: logPart(page), read: page.latest_id };
}
export function pieceOfOld(page: OlderResponse, read: number): Piece | null {
  if (page.around === undefined) return null;
  return { old: { messages: page.messages, cursor: page.cursor, after: page.after ?? null, hole: page.hole ?? false }, log: null, read };
}

/** What to ask for what is above it, or null when nothing is. `logged`: the bot keeps a log at all. */
export function above({ old, log }: Piece, logged: boolean): More | null {
  if (log?.has_earlier) return { log: { before: log.events[0]?.id ?? log.reach } };
  if (!logged) return null;
  if (!old) return { old: {} };
  return old.cursor === null ? null : { old: { before: old.cursor } };
}

/** What to ask for what is below it. */
export function below({ old, log }: Piece): More {
  if (!log && old && old.after !== null) return { old: { after: old.after } };
  return { log: { after: log?.reach ?? 0 } };
}

export function withLog(piece: Piece, page: ThreadResponse, end: "above" | "below"): Piece {
  const more = logPart(page);
  const { log } = piece;
  if (!log) return { ...piece, log: { ...more, has_earlier: false } };
  return {
    ...piece,
    log: {
      events: byId([...log.events, ...more.events]),
      later: byId([...log.later, ...more.later]),
      has_earlier: end === "above" ? more.has_earlier : log.has_earlier,
      reach: end === "above" ? log.reach : Math.max(log.reach, more.reach),
      linked: { ...log.linked, ...more.linked },
    },
  };
}

/** The ones that were not there yet, in front of it or behind it. */
export function withOlder<T extends OldPart>(old: T, page: OlderResponse, end: "above" | "below"): T {
  const known = new Set(old.messages.map(({ id }) => id));
  const more = page.messages.filter(({ id }) => !known.has(id));
  if (end === "above") return { ...old, messages: [...more, ...old.messages], cursor: page.cursor };
  return { ...old, messages: [...old.messages, ...more], after: page.after ?? null, hole: page.hole ?? false };
}

export function withOld(piece: Piece, page: OlderResponse, end: "above" | "below"): Piece {
  if (piece.old) return { ...piece, old: withOlder(piece.old, page, end) };
  return { ...piece, old: { messages: page.messages, cursor: page.cursor, after: null, hole: page.hole ?? false } };
}

/** Whether nothing is between it and the newest page. */
export function touches({ old, log }: Piece, newest: ThreadResponse): boolean {
  const first = newest.events[0]?.id;
  if (!log) return old?.after === null && !newest.has_earlier;
  return !newest.has_earlier || first === undefined || first <= log.reach;
}

/** The newest page with what is in the piece above it. */
export function joined({ log }: Piece, newest: ThreadResponse): ThreadResponse {
  const first = log?.events[0]?.id;
  if (!log || first === undefined || !newest.has_earlier) return newest;
  const begins = newest.events[0]?.id ?? Infinity;
  if (begins <= first) return newest;
  return {
    ...newest,
    events: byId([...log.events, ...newest.events]),
    has_earlier: log.has_earlier,
    linked: { ...log.linked, ...newest.linked },
  };
}

/** Whether what is on a page goes back to `place`. */
export const goesBackTo = (place: Place, page: ThreadResponse): boolean =>
  !page.has_earlier || (typeof place === "number" && (page.events[0]?.id ?? Infinity) <= place);

/** What says something about an earlier event, and adds nothing of its own. */
const ABOUT = new Set<string>([
  "edit", "delete", "changed", "cancelled", "tap", "buttons_removed", "nothing_new", "progress",
]);

const HOLE: Omit<LineItem, "key" | "ts"> = { type: "line", id: 0, text: "Messages may be missing here" };

/** What was said before the log, and a line at its end when something can be missing there. */
export function oldItems({ messages, hole }: OldPart): ViewItem[] {
  const last = messages.at(-1);
  return [...olderItems(messages), ...(hole ? [{ ...HOLE, key: `hole:${last?.id ?? ""}`, ts: last?.at ?? 0 }] : [])];
}

/**
 * What the piece looks like. `newest` is not in it, but can say something about it.
 * A run in it only goes on when it is the one that goes on now.
 */
export function pieceItems({ old, log }: Piece, newest: ThreadResponse): ViewItem[] {
  if (!log) return old ? oldItems(old) : [];
  const own = new Set(log.events.map(({ id }) => id));
  const events = byId([...newest.events.filter(({ kind }) => ABOUT.has(kind)), ...log.later, ...log.events]);
  const isOwn = ({ id }: ViewItem) => own.has(id);
  const items = foldThread(events).flatMap((item): ViewItem[] => {
    if (item.type !== "quiet") return isOwn(item) ? [item] : [];
    const checks = item.checks.map((check) => ({ ...check, items: check.items.filter(isOwn) })).filter((check) => check.items.length > 0);
    return checks.length > 0 ? [{ ...item, checks }] : [];
  });
  const { live } = newest;
  const goes = live && items.some((item) => item.type === "run" && item.instanceId === live.instance_id);
  const known = new Set(log.events.map((event) => event.message_id));
  const said = old && { ...old, messages: old.messages.filter(({ id }) => !known.has(id)) };
  return [...(said ? oldItems(said) : []), ...settleRuns(items, goes ? live : null)];
}

/** The item that holds what was said at `place`, or in the log the last one before it, or else the first after it. */
export function itemAt(items: readonly ViewItem[], place: Place): ViewItem | null {
  const all = unfolded(items);
  // What was posted with an answer comes before it and has the same message.
  if (typeof place === "string") return all.findLast((item) => "pieces" in item && item.pieces.includes(place)) ?? null;
  const before = all.reduce<ViewItem | null>(
    (best, item) => (item.id > 0 && item.id <= place && item.id > (best?.id ?? 0) ? item : best), null,
  );
  return before ?? all.find((item) => item.id > place) ?? null;
}
