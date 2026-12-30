/*
 * When something that is put off comes back. All in the time of this device,
 * because "tonight" is where you are and not where the bot runs.
 */

const HOUR = 3600;
const EVENING = 20;
const MORNING = 9;
/** From here on tonight is too close to be of use. */
const EVENING_ENDS = 19;
/** Up to here you are still up, and the morning is the one that comes. */
const NIGHT_ENDS = 4;

/** Nothing is away for longer. The bot has the same limit. */
const MAX_DAYS = 14;
/** With this many in the inbox or fewer the bot brings back what waits for that. */
export const SHORT_LIST = 3;

/** When something that is put off comes back. */
export interface Moment {
  /** Unix seconds, null for now. */
  until: number | null;
  /** Or sooner: once the inbox is short, and then `until` is the latest moment. */
  short: boolean;
}

export interface LaterOption {
  name: string;
  /** Unix seconds. */
  until: number;
}

/** That many days on, at that hour. Through the calendar, so a day of 23 or 25 hours is right too. */
function at(now: number, days: number, hour: number): number {
  const day = new Date(now * 1000);
  return new Date(day.getFullYear(), day.getMonth(), day.getDate() + days, hour).getTime() / 1000;
}

/** What there is to choose from now. */
export function laterOptions(now: number): LaterOption[] {
  const hour = new Date(now * 1000).getHours();
  const night = hour < NIGHT_ENDS;
  return [
    { name: "In 1 hour", until: Math.floor(now) + HOUR },
    ...(hour < EVENING_ENDS ? [{ name: "Tonight", until: at(now, 0, EVENING) }] : []),
    { name: night ? "This morning" : "Tomorrow morning", until: at(now, night ? 0 : 1, MORNING) },
  ];
}

/** Until the inbox is short. */
export const whenShort = (now: number): Moment => ({ until: Math.floor(now) + MAX_DAYS * 24 * HOUR, short: true });

/** As a field for a day and a time wants it: `2026-11-12T09:00`, on the clock of this device. */
function field(moment: number): string {
  const d = new Date(moment * 1000);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}T${two(d.getHours())}:${two(d.getMinutes())}`;
}

/** What such a field starts with and may hold: the day after tomorrow in the morning, up to two weeks. */
export const ownTime = (now: number) => ({
  first: field(at(now, 2, MORNING)),
  min: field(now + 60),
  max: field(now + MAX_DAYS * 24 * HOUR),
});

/** The moment that was filled in, or null when it can't be that one. */
export function momentOf(filledIn: string, now: number): number | null {
  const moment = new Date(filledIn).getTime() / 1000;
  return moment > now && moment <= now + MAX_DAYS * 24 * HOUR ? moment : null;
}

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "long" });
const date = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

/** `at 20:00`, `tomorrow at 09:00`, `Sunday at 09:00`, `9 Jan at 09:00`. */
export function backAt(until: number, now: number): string {
  const time = `at ${clock.format(until * 1000)}`;
  if (until < at(now, 1, 0)) return time;
  if (until < at(now, 2, 0)) return `tomorrow ${time}`;
  return `${(until < at(now, 7, 0) ? weekday : date).format(until * 1000)} ${time}`;
}

/** The same for what may be back sooner than that. */
export function backWhen({ until, short }: { until: number; short: boolean }, now: number): string {
  const at = backAt(until, now);
  return short ? `when your list is short, at the latest ${at.replace(/^at /, "")}` : at;
}
