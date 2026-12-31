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
  brake: { kept: 10, choices: [0, 5, 10, 15, 20], standing: "open", lifts_at: null, waits: [], off_until: null, off_guess: false },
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
