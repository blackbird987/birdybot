/** What the server answers. Times are unix seconds, ids are strings. */

import type { ThreadEvent } from "./events";

/**
 * Something that waits on the owner. `kind` is one of `WAITING_KINDS` in
 * `src/lib/waiting.ts`. An unknown one is legal and gets a neutral row.
 */
export interface WaitingItem {
  kind: string;
  /** Stable, for lists and dedup. */
  key: string;
  repo: string | null;
  /** The thread it lives in. Null for things that have none. */
  thread_id: string | null;
  title: string;
  detail: string;
  since: number | null;
  /** Its repo is hidden. */
  hidden: boolean;
}

/** One model's own weekly limit. */
export interface ScopedUsage {
  name: string;
  pct: number | null;
  resets_at: number | null;
}

export interface Usage {
  label: string;
  /** Without `ok` there are no fresh figures. */
  state: "ok" | "signed_out" | "expired" | "error";
  session_pct: number | null;
  session_resets_at: number | null;
  week_pct: number | null;
  week_resets_at: number | null;
  scoped: ScopedUsage[];
  fetched_at: number | null;
  /** An older reading, because the last one failed. */
  stale: boolean;
}

export interface RepoSummary {
  name: string;
  description: string;
  hidden: boolean;
  /** @asType integer */
  running: number;
  /** @asType integer */
  waiting: number;
  last_activity_at: number | null;
}

/** A run that is going right now. */
export interface LiveSession {
  instance_id: string;
  thread_id: string;
  repo: string;
  title: string;
  /** What it is working on, one line. */
  headline: string;
  /** What it does at this moment: a file, a command. */
  activity: string;
  started_at: number;
  context_pct: number | null;
  state: "running" | "stalled";
}

export type ThreadState =
  | "queued"
  | "running"
  | "waiting"
  | "completed"
  | "failed"
  | "killed"
  | "closed";

export interface ThreadSummary {
  id: string;
  title: string;
  repo: string;
  state: ThreadState;
  /** The last thing said, one line of plain text. */
  last_line: string;
  last_activity_at: number;
  discord_url: string;
}

export interface HomeResponse {
  generated_at: number;
  waiting: WaitingItem[];
  running: LiveSession[];
  usage: Usage[];
  repos: RepoSummary[];
  /** Newest first over all repos that are not hidden. */
  recent: ThreadSummary[];
}

export interface RepoResponse {
  repo: RepoSummary;
  running: LiveSession[];
  waiting: WaitingItem[];
  recent: ThreadSummary[];
}

/** Newer than `after`, older than `before`, or with neither the newest page. */
export type ThreadRequest = (
  | { after: number }
  | { before: number }
  | { after?: never; before?: never }
) & {
  /**
   * @asType integer
   * @minimum 1
   */
  limit?: number;
};

export interface ThreadResponse {
  thread: ThreadSummary;
  /** Oldest first, with the gaps that fall inside the page's id range. */
  events: ThreadEvent[];
  /** Send this as `after` next time. It moves on even when no event was new. */
  next_after: number;
  has_more: boolean;
  has_earlier: boolean;
  /** The newest id in the whole log. */
  latest_id: number;
  /**
   * When recording started, if this thread began before that. Null when the log
   * has the whole thread.
   */
  log_started_at: number | null;
  live: LiveSession | null;
}

/** One message on the event stream. A reconnect sends the last event id. */
export type StreamMessage =
  | { type: "hello"; latest_id: number }
  | { type: "event"; event: ThreadEvent }
  | { type: "live"; thread_id: string; live: LiveSession | null }
  /** Fetch the home screen again. */
  | { type: "home_changed" }
  /** Too far behind to catch up: drop what you have and fetch the page again. */
  | { type: "resync"; latest_id: number }
  | { type: "heartbeat"; ts: number }
  | { type: "error"; error: ErrorBody };

export type ErrorCode =
  | "unauthorized"
  | "not_found"
  | "bad_request"
  | "rate_limited"
  | "unavailable"
  | "internal";

export interface ErrorBody {
  code: ErrorCode;
  message: string;
  /** Seconds. */
  retry_after?: number;
}

export interface ErrorResponse {
  error: ErrorBody;
}
