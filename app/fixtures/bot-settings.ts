import type { BotSettings } from "../contract";
import { NOW } from "./build";
import { busyHome } from "./home";

/** What is set for the whole bot. */
export const botSettings: BotSettings = {
  usage: busyHome.usage,
  usage_note: null,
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
