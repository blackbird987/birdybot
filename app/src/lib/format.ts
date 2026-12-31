/** Formatting. Every time is unix seconds. */

export const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** `now`, `5m`, `3h`, `2d`, `6w`. Past and future look the same. */
export function shortAgo(ts: number, now: number): string {
  const s = Math.abs(now - ts);
  if (s < MINUTE) return "now";
  if (s < HOUR) return `${Math.floor(s / MINUTE)}m`;
  if (s < DAY) return `${Math.floor(s / HOUR)}h`;
  if (s < 14 * DAY) return `${Math.floor(s / DAY)}d`;
  return `${Math.floor(s / (7 * DAY))}w`;
}

/** `just now`, `5m ago`, `in 3h`. */
export function ago(ts: number, now: number): string {
  const short = shortAgo(ts, now);
  if (short === "now") return "just now";
  return ts > now ? `in ${short}` : `${short} ago`;
}

/** `4 min`, `3 h`, `2 days`: one round number, for how old or how often something is. */
export function span(seconds: number): string {
  const s = Math.max(0, seconds);
  if (Math.round(s) < MINUTE) return `${Math.round(s)} s`;
  if (Math.round(s / MINUTE) < 120) return `${Math.round(s / MINUTE)} min`;
  if (Math.round(s / HOUR) < 48) return `${Math.round(s / HOUR)} h`;
  return `${Math.round(s / DAY)} days`;
}

/** `just now`, `4 min ago`, `9 days ago`. */
export const since = (ts: number, now: number): string => (now - ts < MINUTE ? "just now" : `${span(now - ts)} ago`);

/** `45s`, `12m 05s`, `2h 10m`. */
export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  const pad = (n: number) => String(n).padStart(2, "0");
  if (s < MINUTE) return `${s}s`;
  if (s < HOUR) return `${Math.floor(s / MINUTE)}m ${pad(s % MINUTE)}s`;
  return `${Math.floor(s / HOUR)}h ${pad(Math.floor((s % HOUR) / MINUTE))}m`;
}

/** `45s`, `12 min`, `2h 10m`: where the seconds say nothing. */
export function minutes(seconds: number): string {
  const s = Math.round(seconds);
  return s < MINUTE || s >= HOUR ? duration(s) : `${Math.floor(s / MINUTE)} min`;
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const kb = n / 1024;
  if (kb < 1024) return `${Math.round(kb)} KB`;
  return `${(kb / 1024).toFixed(1)} MB`;
}

const time = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

export const clock = (ts: number): string => time.format(ts * 1000);
export const date = (ts: number): string => day.format(ts * 1000);

/** What the clock says there. Null for a place this browser does not know. */
export function clockIn(zone: string, ts: number): string | null {
  try {
    return new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: zone }).format(ts * 1000);
  } catch {
    return null;
  }
}

/** The clock today, the date before that. */
export const when = (ts: number, now: number): string =>
  date(ts) === date(now) ? clock(ts) : `${date(ts)}, ${clock(ts)}`;

/** One line of markdown as plain text, for headlines and previews. */
function plainLine(markdown: string): string {
  return markdown
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s*(-?#{1,6}|>|[-*+]|\d+\.)\s+/, "")
    .replace(/\*{1,3}|~~|`+/g, "")
    .trim();
}

/** The first line of a text that says something. */
export function headline(markdown: string): string {
  let inCode = false;
  for (const line of markdown.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) inCode = !inCode;
    else if (!inCode && /[\p{L}\p{N}]/u.test(line)) return plainLine(line);
  }
  return "";
}
