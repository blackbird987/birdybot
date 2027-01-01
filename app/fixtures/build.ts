import type { Actor, Button, FileKind, KnownEvent, KnownKind, ThreadActions, ThreadEvent } from "../contract";

/** All sample times count back from here, so a screenshot is the same any day. */
export const NOW = Date.UTC(2026, 11, 22, 14, 30) / 1000;

export const minutesAgo = (n: number): number => NOW - n * 60;
export const hoursAgo = (n: number): number => minutesAgo(n * 60);
export const daysAgo = (n: number): number => hoursAgo(n * 24);

/** When the made-up bot began to record. */
export const LOG_STARTED = daysAgo(3);

/** Looks like a Discord id and cannot be one: they all start with 90000000. */
export const fakeId = (n: number): string => `90000000${String(n).padStart(11, "0")}`;

/** Less than the real list, which the bot gives. */
export const fileKinds: FileKind[] = [
  { name: "document", endings: [".docx", ".pdf"], most: 20 * 1024 * 1024 },
  { name: "picture", endings: [".gif", ".jpeg", ".jpg", ".png", ".webp"], most: 8 * 1024 * 1024 },
  { name: "text file", endings: [".csv", ".diff", ".env", ".log", ".md", ".py", ".ts", ".txt"], most: 1024 * 1024 },
];

type DataOf<K extends KnownKind> = Extract<KnownEvent, { kind: K }>["data"];

interface Rest {
  actor?: Actor;
  source?: string;
  /** Number of the message, see `fakeId`. */
  msg?: number;
  run?: string;
}

/** Events the log has no thread for. */
export const isAboutTheLog = (kind: string): boolean => ["gap", "removed", "copied"].includes(kind);

/** Collects the events of one thread. Ids skip a few, as in the real log. */
export function recorder(threadId: string, firstId: number) {
  const events: ThreadEvent[] = [];
  let id = firstId;
  const push = (ago: number, kind: string, body: string, data: object, rest: Rest) => {
    id += 1 + (events.length % 4);
    events.push({
      id,
      ts: minutesAgo(ago),
      thread_id: isAboutTheLog(kind) ? "" : threadId,
      kind,
      actor: rest.actor ?? "bot",
      source: rest.source ?? "",
      message_id: rest.msg === undefined ? null : fakeId(rest.msg),
      instance_id: rest.run ?? null,
      body,
      data: data as Record<string, unknown>,
    });
  };
  return {
    events,
    /** `ago` is in minutes. */
    add<K extends KnownKind>(ago: number, kind: K, body: string, data: DataOf<K>, rest: Rest = {}) {
      push(ago, kind, body, data, rest);
    },
    addUnknown(ago: number, kind: string, body: string, data: Record<string, unknown>) {
      push(ago, kind, body, data, {});
    },
  };
}

/** What can be done to a session when that is nothing. */
export const NO_ACTIONS: ThreadActions = { stop: null, branch: null, later: null, can: {}, open: [], started: [], answers: {} };

export const choices = (run: string, ...labels: string[]): Button[] =>
  labels.map((label, n) => ({ label, data: `choice:${run}:${n}` }));
