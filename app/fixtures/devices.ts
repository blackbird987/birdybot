import type { DevicesResponse, KnownDevice } from "../contract";
import { minutesAgo } from "./build";

const DAY = 24 * 60;
const device = (id: string, name: string, paired: number, seen: number, more: Partial<KnownDevice> = {}): KnownDevice => ({
  id: id.repeat(16), name, created_at: minutesAgo(paired), last_seen_at: minutesAgo(seen), this: false, added_by: null,
  added: [], push: false, pings: "all", ...more,
});

/** A phone that let two others in, and a computer that came in through Discord. */
export const devices: DevicesResponse = {
  devices: [
    device("a", "Linux Firefox", 40 * DAY, 9 * DAY),
    device("b", "Android Chrome", 12 * DAY, 0, { this: true, added: ["c".repeat(16), "d".repeat(16)] }),
    device("c", "Android app", 2 * DAY, 35, { added_by: "Android Chrome", added: ["d".repeat(16)] }),
    device("d", "Linux app", 90, 4, { added_by: "Android app" }),
  ],
  android: { version: "1.0.0", bytes: 148_300 },
};
