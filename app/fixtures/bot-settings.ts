import type { BotSettings } from "../contract";
import { busyHome } from "./home";

/** What is set for the whole bot. */
export const botSettings: BotSettings = {
  usage: busyHome.usage,
  usage_note: null,
};
