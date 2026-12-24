import type { LiveBlock, LiveCard, LiveCardHead, LiveList, LivePageResponse, LiveRow, LiveRowResponse } from "../contract";
import type { RowPlace } from "../src/lib/router";
import { daysAgo, hoursAgo, minutesAgo, NOW } from "./build";

/** Made-up results: a project that measures things, and one that watches over things. */
export const RESULTS_REPO = "tide-tables";
export const WATCH_REPO = "kettle";

const head = (name: string, title: string, more: Partial<LiveCardHead> = {}): LiveCardHead => ({
  name, title, updated_at: minutesAgo(4), every: 300, scope: null, problem: null, stale: false, ...more,
});
const row = (id: string, title: string, more: Partial<LiveRow> = {}): LiveRow => ({
  id, title, tag: null, text: null, value: null, at: null, tone: null, has_detail: false, ...more,
});
const list = (rows: LiveRow[], more: Partial<LiveList> = {}): LiveList => ({ kind: "list", title: null, rows, total: null, empty: null, ...more });

const DAYS = ["Wed", "Thu", "Fri", "Sat", "Sun", "Mon", "Tue"];
const STATIONS = ["Gull Point", "Old Weir", "Sandy Neck", "Mill Creek", "Far Skerry", "Long Pier"];

const stations = STATIONS.map((name, n) =>
  row(`station-${n + 1}`, name, {
    tag: n === 4 ? "manual" : null,
    text: n === 4 ? "No reading since the storm, the sensor may be under water" : `High water ${(3.1 + n * 0.2).toFixed(1)} m, low water 0.${n + 3} m`,
    value: n === 4 ? "no reading" : `${(n * 3) % 7} min off`,
    at: n === 4 ? daysAgo(2) : minutesAgo(4 + n * 9),
    tone: n === 4 ? "problem" : "ok",
    has_detail: n !== 5,
  }));

const forecasts = Array.from({ length: 31 }, (_, n) =>
  row(`forecast-${31 - n}`, `Forecast ${31 - n} for ${STATIONS[n % STATIONS.length]}`, { value: `${n % 9} min off`, at: hoursAgo(6 * n + 1) }));

const RESULTS: LiveCard[] = [
  {
    ...head("accuracy", "Accuracy", { scope: "7 days" }),
    blocks: [
      { kind: "stats", title: null, stats: [{ value: "+38 min", label: "better than the old tables", tone: null }] },
      {
        kind: "chart", title: null, form: "bars", prefix: "", suffix: " min", decimals: null, caption: "Minutes gained on the old tables, per day",
        points: [6, 11, -4, 14, null, -2, 13].map((value, n) => ({ label: DAYS[n]!, value })),
      },
      {
        kind: "stats", title: null,
        stats: [
          { value: "214", label: "tides", tone: null },
          { value: "91%", label: "within 5 min", tone: "ok" },
          { value: "3", label: "missed", tone: "problem" },
        ],
      },
    ],
  },
  {
    ...head("stations", "Stations", { scope: "today" }),
    blocks: [list(stations), { kind: "link", title: null, label: "The map of all stations", url: "https://example.com/stations?day=today" }],
  },
  { ...head("forecasts", "Forecasts", { every: null, updated_at: hoursAgo(1) }), blocks: [list(forecasts, { total: 1240 })] },
  {
    ...head("wind", "Wind", { updated_at: hoursAgo(3), stale: true }),
    blocks: [
      {
        kind: "chart", title: "Wind at Gull Point", form: "line", prefix: "", suffix: " m/s", decimals: 1, caption: null,
        points: [7.2, 7.9, 8.4, null, 9.8, 11.2, 10.6, 9.1].map((value, n) => ({ label: `${String(n * 3).padStart(2, "0")}:00`, value })),
      },
    ],
  },
  { ...head("booklet", "booklet", { updated_at: null, every: null, problem: "The file is not valid JSON (line 12)" }), blocks: [] },
];

const WATCH: LiveCard[] = [
  {
    ...head("kettle", "The kettle", { every: 60, updated_at: minutesAgo(1) }),
    blocks: [
      { kind: "status", title: null, word: "Warm", tone: "ok", text: "Holds 80 degrees for tea", at: minutesAgo(32) },
      {
        kind: "stats", title: null,
        stats: [
          { value: "80 °C", label: "now", tone: null },
          { value: "1.2 l", label: "water", tone: null },
        ],
      },
    ],
  },
  {
    ...head("checks", "Checks", { every: 3600, updated_at: minutesAgo(20) }),
    blocks: [
      list([
        row("lid", "Lid", { tone: "ok", value: "closed" }),
        row("filter", "Filter", { tone: "problem", value: "change it" }),
        row("timer", "Timer", { tone: "off", value: "not set" }),
      ]),
      { kind: "text", title: null, text: "The filter lasts about <b>60</b> days. This one is from *October*." },
    ],
  },
  { ...head("cups", "Cups today", { every: 3600, updated_at: minutesAgo(50) }), blocks: [list([], { empty: "Nobody had tea yet" })] },
  { ...head("plan", "Plan", { every: null, updated_at: daysAgo(9) }), blocks: [{ kind: "unknown", name: "floor-plan" }, { kind: "text", title: null, text: "Two more kettles in spring." }] },
];

const pages: Record<string, LivePageResponse> = {
  [RESULTS_REPO]: { generated_at: NOW, problems: [], cards: RESULTS },
  [WATCH_REPO]: { generated_at: NOW, problems: ["1 file has a name that can't be used: only small letters, digits and hyphens, at most 40, and then .json"], cards: WATCH },
};

export const livePage = (name: string): LivePageResponse => pages[name] ?? { generated_at: NOW, problems: [], cards: [] };

/** What a project's own page says about it. */
export function livePageCount(name: string) {
  const page = pages[name];
  return page ? { cards: page.cards.length, problems: page.problems.length } : null;
}

function detailOf({ title, value, tone }: LiveRow): LiveBlock[] {
  return [
    { kind: "stats", title: null, stats: [{ value: value ?? "", label: "at the last tide", tone: null }] },
    {
      kind: "chart", title: null, form: "line", prefix: "", suffix: " m", decimals: 1, caption: "Water level today",
      points: [0.4, 1.3, 2.6, 3.1, 2.5, 1.2, 0.5].map((height, n) => ({ label: `${String(n * 2).padStart(2, "0")}:00`, value: tone === "problem" ? null : height })),
    },
    list([
      row("sensor", "Sensor", { tone, value: tone === "problem" ? "silent" : "answers" }),
      row("battery", "Battery", { tone: "ok", value: "82%" }),
    ], { title: "Equipment" }),
    { kind: "text", title: null, text: `${title} was measured by hand until last spring.` },
  ];
}

export function liveRow(name: string, place: RowPlace): LiveRowResponse | null {
  const card = pages[name]?.cards.find((c) => c.name === place.card);
  const found = card?.blocks.flatMap((b) => (b.kind === "list" ? b.rows : [])).find((r) => r.id === place.row);
  if (!card || !found?.has_detail) return null;
  const { blocks: _, ...top } = card;
  return { generated_at: NOW, card: top, row: found, detail: detailOf(found) };
}
