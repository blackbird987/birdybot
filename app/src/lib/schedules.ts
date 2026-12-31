import type { OnceAt, OwnSchedule, ScheduleWhen, Weekday } from "../../contract";
import { ago, clock, clockIn, MINUTE, span } from "./format";

const HOUR = 60 * MINUTE;
/** The longest time between two runs of one that is made here. */
export const MOST_HOURS = 7 * 24;

const DAY_NAMES: { readonly [day in Weekday]: string } = {
  mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday",
};
export const DAYS = Object.entries(DAY_NAMES) as [Weekday, string][];
const WEEK = DAYS.map(([day]) => day);

export const listed = (things: readonly string[]): string =>
  things.length < 2 ? (things[0] ?? "") : `${things.slice(0, -1).join(", ")} and ${things.at(-1)}`;

function daysText(days: readonly Weekday[]): string {
  const on = WEEK.filter((day) => days.includes(day));
  if (on.length === 0 || on.length === WEEK.length) return "Every day";
  if (on.join() === "mon,tue,wed,thu,fri") return "Every weekday";
  if (on.join() === "sat,sun") return "Every Saturday and Sunday";
  return `Every ${on.length === 1 ? DAY_NAMES[on[0]!] : listed(on.map((day) => DAY_NAMES[day].slice(0, 3)))}`;
}

function everyText(secs: number): string {
  if (secs % HOUR !== 0) return `Every ${span(secs)}`;
  const hours = secs / HOUR;
  if (hours >= 48 && hours % 24 === 0) return `Every ${hours / 24} days`;
  return hours === 1 ? "Every hour" : `Every ${hours} hours`;
}

/** It is what the clock on the bot's wall says, so nothing here may turn it into another time. */
function onceText({ once }: OnceAt): string {
  const at = new Date(`${once}Z`);
  if (Number.isNaN(at.getTime())) return "Once";
  const day = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" }).format(at);
  return `Once, on ${day} at ${once.slice(11)}`;
}

/** `Every day at 08:00`, `Every 6 hours`, `Once, on Friday 2 January at 14:00`. */
export function whenText(when: ScheduleWhen): string {
  if ("at" in when) return `${daysText(when.days)} at ${when.at}`;
  return "every_secs" in when ? everyText(when.every_secs) : onceText(when);
}

/** What it may do. The shell stays open to one that may only read, so this promises no more than that. */
export const mayText = (changeFiles: boolean): string => (changeFiles ? "It may change files." : "It may read, not change files.");

/** Where the clock stands that it goes by, when that is not the one of this device. */
export function otherClock(zone: string, now: number): string | null {
  const there = clockIn(zone, now);
  if (there === null || there === clock(now)) return null;
  // `America/New_York` is New York to a person.
  return `${zone.slice(zone.lastIndexOf("/") + 1).replaceAll("_", " ")}, where it is ${there} now`;
}

/** What it does now or next. */
export function comingText({ running, held, paused, over, next }: OwnSchedule, now: number): string {
  if (running) return "It runs now.";
  if (held) return "It should have run, and waits for what is kept of the week.";
  if (paused) return over ? "Off. Its moment has gone by." : "Off.";
  if (next === null || next <= now + MINUTE) return "It is about to run.";
  return `Next run ${ago(next, now)}.`;
}

export function lastText({ last }: OwnSchedule, now: number): string | null {
  if (last === null) return null;
  const by = last.by_hand ? ", started by you" : "";
  switch (last.how) {
    case "ok":
      return `Worked ${ago(last.at, now)}${by}`;
    case "failed":
      return `Failed ${ago(last.at, now)}${by}`;
    case "cut":
      return `Cut off by a restart ${ago(last.at, now)}${by}. It did not start again.`;
    case null:
      return `Ran ${ago(last.at, now)}${by}`;
  }
}
