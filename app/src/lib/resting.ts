import type { RestingItem } from "../../contract";
import { minutes, span } from "./format";
import { backAt } from "./later";

const HOUR = 3600;

const elapsed = (seconds: number): string => (seconds < HOUR ? minutes(Math.max(0, seconds)) : span(seconds));

/** `3 others`, `1 other`. */
export const others = (count: number): string => `${count} ${count === 1 ? "other" : "others"}`;

/** What a session waits for and until when: `Wakes at 14:20: the build should be done`. */
export function restText({ why, what, since, until, count }: RestingItem, now: number): string {
  const due = until !== null && until <= now;
  const about = (words: string) => (what ? `${words}: ${what}` : words);
  switch (why) {
    case "wake":
      return about(until === null || due ? "Wakes any moment" : `Wakes ${backAt(until, now)}`);
    case "watch":
      return [what || "A job", elapsed(now - since)].join(", ");
    case "usage":
      return about(until === null || due ? "Usage limit" : `Usage limit, back ${backAt(until, now)}`);
    case "brake":
      return about(until === null || due ? "Weekly brake" : `Weekly brake, until ${backAt(until, now).replace(/^at /, "")}`);
    case "restart":
      return about("After the restart");
    case "others":
      return `Waits for ${others(count)}`;
  }
}
