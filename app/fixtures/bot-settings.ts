import type { BotSettings } from "../contract";
import { NOW } from "./build";
import { busyHome } from "./home";

/** What is set for the whole bot. */
export const botSettings: BotSettings = {
  usage: busyHome.usage,
  usage_note: null,
  quiet: {
    on: true,
    times: { start: "23:00", end: "07:30" },
    zone: "Europe/Amsterdam",
    usual: null,
    until: null,
    awake: false,
    away_min: 20,
  },
  brake: { kept: 10, amounts: [0, 5, 10, 15, 20], standing: "open", lifts_at: null, waits: [], off_until: null, off_guess: false },
  schedules: [
    {
      id: "s-1", name: "Look at the berths of today", repo: "harbor", change_files: false,
      text: "Look at the berths of today.\nName the ones that are double booked, and who to call.",
      when: { at: "08:00", days: [] }, paused: false, running: false, held: false, over: false, next: NOW + 3 * 3600 + 60,
      last: { at: NOW - 21 * 3600, how: "ok", said: "Nothing is double booked. Berth 14 is empty until noon.", by_hand: false },
    },
    {
      id: "s-2", name: "Update the tide tables", repo: "tide-tables", change_files: true, text: "Update the tide tables",
      when: { at: "06:15", days: ["mon", "thu"] }, paused: false, running: false, held: false, over: false, next: NOW + 40 * 3600,
      last: { at: NOW - 9 * 3600, how: "failed", said: "The page with the figures did not load.", by_hand: true },
    },
    {
      id: "s-3", name: "Count the apples", repo: "orchard", change_files: false, text: "Count the apples",
      when: { every_secs: 6 * 3600 }, paused: true, running: false, held: false, over: false, next: null, last: null,
    },
  ],
  nudges: [
    { id: "n-1", text: "See which packages have an update that fixes a leak", repo: "copper-fox", every_secs: 7 * 86400, next: NOW + 2 * 86400 + 60 },
  ],
  bot: {
    version: "1.4.0",
    since: NOW - 26 * 3600,
    newer: { version: "1.5.0", changes: ["The berth list loads twice as fast"] },
    restart: null,
    works: ["A calendar that works on a phone", "A schedule in orchard"],
    longest_min: 60,
    background_min: 120,
  },
};
