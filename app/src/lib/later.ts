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
