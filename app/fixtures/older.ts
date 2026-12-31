import type { OlderMessage, OlderRequest, OlderResponse } from "../contract";
import { daysAgo, fakeId } from "./build";
import { OLD_THREAD } from "./home";
import { ODD_THREAD } from "./odd-thread";
import { sketches } from "./pictures";

/** What was said before the log started, a page at a time and the newest first. */
const message = (n: number, days: number, minutes: number, from: OlderMessage["from"], text: string,
  pictures: OlderMessage["pictures"] = []): OlderMessage => ({
  id: fakeId(5000 + n), at: daysAgo(days) + minutes * 60, from, text, pictures,
});

const BRIEF = `Build the first version of the tide chart.

What it has to do:
- draw the height of the water for one day at one station
- show the time under the curve, in the local time of the station
- mark high and low water with the time and the height

What it does not have to do yet:
- more than one station
- a legend, there is one curve
- anything when you touch it

Read the notes in the folder with the measurements first. The times in there are in UTC. Check the result against the printed table of the harbour, and say what does not match.`;

const LAST_ANSWER = `**The curve is smooth now, and it fits on a phone.**

I draw it through the measured points with a monotone curve, so it never goes above a real high water. On a narrow screen the hours are three apart, so they no longer touch.

What I checked:
- the four high and low waters of the sample day are within two minutes of the printed table
- the chart is readable from 320 pixels wide

One thing is open: the station at the lock measures every ten minutes and not every minute. Its curve is a little flat at the top. That needs its own fix.`;

const FIRST: OlderMessage[] = [
  message(1, 12, 0, "owner", "Can we draw the tide of today as a chart? Only Westkade for now."),
  message(2, 12, 3, "session", "Yes. The measurements of Westkade are complete, one per minute. I would draw one line for the height of the water, with the time below it.\n\nShall I write down what it has to do first?"),
  message(3, 12, 9, "owner", "Yes, and then build it"),
  message(4, 12, 10, "bot", BRIEF),
  message(5, 12, 31, "session", "The first version is there. High and low water match the printed table, only the last hour of the day is missing. I am looking at why."),
  message(6, 12, 31, "bot", "Merged into main, 3 files"),
];
const SECOND: OlderMessage[] = [
  message(7, 11, 0, "owner", "It looks jagged, and on my phone the hours are on top of each other", sketches("phone")),
  message(8, 11, 14, "bot", "The same day, before and after", sketches("wide", "small")),
  message(9, 11, 14, "session", LAST_ANSWER),
  message(10, 11, 15, "bot", "Merged into main, 1 file"),
];
const ODD: OlderMessage[] = [
  message(20, 6, 0, "guest", "Who looks after the lantern shop at night?"),
  message(21, 6, 2, "session", "I do. Once a night I look at the open orders, the failed payments and the stock."),
];

const PAGES: { [thread: string]: OlderMessage[][] } = { [OLD_THREAD]: [SECOND, FIRST], [ODD_THREAD]: [ODD] };

export function older(thread: string, request: OlderRequest = {}): OlderResponse | null {
  const pages = PAGES[thread] ?? [];
  const { before, after, around } = { before: undefined, after: undefined, around: undefined, ...request };
  let at = 0;
  if (before !== undefined) at = pages.findIndex((page) => page[0]?.id === before) + 1;
  else if (after !== undefined) at = pages.findIndex((page) => page.at(-1)?.id === after) - 1;
  else if (around !== undefined) at = pages.findIndex((page) => page.some(({ id }) => id === around));
  if (around !== undefined && at < 0) return null;
  const messages = pages[at] ?? [];
  const page = { messages, cursor: pages[at + 1] ? (messages[0]?.id ?? null) : null };
  if (after === undefined && around === undefined) return page;
  return { ...page, ...(around !== undefined && { around }), after: at > 0 ? (messages.at(-1)?.id ?? null) : null };
}

export const allOlder = (thread: string): OlderMessage[] => (PAGES[thread] ?? []).toReversed().flat();

export const olderPicture = (thread: string, id: string, at: number) =>
  PAGES[thread]?.flat().find((m) => m.id === id)?.pictures.find((p) => p.at === at);
