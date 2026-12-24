import type { LiveChart } from "../../contract";

/*
 * Where everything in a chart goes, in pixels. Nothing is drawn in here:
 * components/live/chart.tsx does that.
 */

type Chart = Pick<LiveChart, "form" | "points" | "prefix" | "suffix" | "decimals">;

/** A point that was measured. `x` is its middle, `y` its data end. */
export interface Mark {
  index: number;
  value: number;
  x: number;
  y: number;
}

export interface Label {
  text: string;
  x: number;
  y: number;
  anchor: "start" | "middle" | "end";
}

export interface Drawing {
  height: number;
  /** The middle of every point, also of one that was not measured. */
  across: readonly number[];
  /** The line at zero, null when zero is not in the picture. */
  zero: number | null;
  marks: readonly Mark[];
  /** One per bar, in the order of `marks`. Empty for a line. */
  bars: readonly { path: string; gain: boolean }[];
  /** The line in pieces: a point that was not measured is a gap. */
  lines: readonly string[];
  /** Points of a line with a gap on both sides, and its last one. */
  dots: readonly Mark[];
  labels: readonly Label[];
  axis: readonly Label[];
}

const HEIGHT = { bars: 160, line: 128 };
/** Room for a label over the highest point, and under the lowest. */
const ROOM = 22;
/** Room for the end dot of a line. */
const EDGE = 6;
const BAR = { width: 24, gap: 2, radius: 4, least: 2 };
/** How far a label may move away from its bar to stay clear of the next one. */
const REACH = 26;

/** About as wide as this is at 12 pixels. A bit more, so two never touch. */
export const textWidth = (text: string): number => [...text].length * 7;

const digits = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const small = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 3 });
const fixed = new Map<number, Intl.NumberFormat>();

/** One per number of decimals. Making one is slow, and a chart writes all its points whenever a finger moves. */
function withDecimals(decimals: number): Intl.NumberFormat {
  const format =
    fixed.get(decimals) ??
    new Intl.NumberFormat("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  fixed.set(decimals, format);
  return format;
}

const hasLosses = (points: Chart["points"]): boolean => points.some(({ value }) => value !== null && value < 0);

/** `+$12.40`, `−3%`, `17`. A plus only where there are losses too, so gains and losses never look alike. */
export function valueText(value: number, { points, prefix, suffix, decimals }: Omit<Chart, "form">): string {
  const size = Math.abs(value);
  const text = (decimals !== null ? withDecimals(decimals) : size < 1 ? small : digits).format(size);
  const sign = !/[1-9]/.test(text) ? "" : value < 0 ? "\u2212" : hasLosses(points) ? "+" : "";
  return sign + prefix + text + suffix;
}

/** What the lowest and the highest pixel stand for. */
function domain(form: Chart["form"], values: readonly number[]): [low: number, high: number] {
  const min = Math.min(...values);
  const max = Math.max(...values);
  if (form === "bars" || (min >= 0 && max - min >= max / 4) || (max <= 0 && max - min >= -min / 4)) {
    const low = Math.min(0, min);
    const high = Math.max(0, max);
    return low === high ? [0, 1] : [low, high];
  }
  // Far from zero, so that would flatten it. A flat line goes through the middle.
  const spare = (max - min) / 8 || Math.abs(max) || 1;
  return [min - spare, max + spare];
}

/** Rounded where the value is, straight on the zero line. */
function barPath(x: number, width: number, zero: number, y: number): string {
  const up = y < zero;
  const r = Math.min(BAR.radius, width / 2, Math.abs(zero - y));
  const shoulder = up ? y + r : y - r;
  const [left, right] = [x - width / 2, x + width / 2].map(round);
  return `M${left} ${round(zero)}V${round(shoulder)}Q${left} ${round(y)} ${round(x - width / 2 + r)} ${round(y)}H${round(x + width / 2 - r)}Q${right} ${round(y)} ${right} ${round(shoulder)}V${round(zero)}Z`;
}
const round = (n: number): number => Math.round(n * 100) / 100;

interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}
const touch = (a: Box, b: Box): boolean => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

/** As close to `x` as it can be without leaving the picture. */
function within(text: string, x: number, width: number): Pick<Label, "x" | "anchor"> & { left: number; right: number } {
  const size = Math.min(textWidth(text), width);
  if (x - size / 2 < 0) return { x: 0, anchor: "start", left: 0, right: size };
  if (x + size / 2 > width) return { x: width, anchor: "end", left: width - size, right: width };
  return { x, anchor: "middle", left: x - size / 2, right: x + size / 2 };
}

/** The latest, the best and the worst, in that order: one that has no room is left out. */
function labelsOf(chart: Chart, marks: readonly Mark[], zero: number | null, width: number, height: number, bar: number): Label[] {
  const latest = marks.at(-1);
  if (!latest) return [];
  const best = marks.reduce((a, b) => (b.value > a.value ? b : a));
  const worst = marks.reduce((a, b) => (b.value < a.value ? b : a));
  const taken: Box[] = [];
  const labels: Label[] = [];
  for (const mark of new Set([latest, best, worst])) {
    const text = valueText(mark.value, chart);
    const place = within(text, mark.x, width);
    let under: boolean;
    let y = mark.y;
    if (chart.form === "bars") {
      under = mark.value < 0;
      // Past the bars beside it that it would lie on.
      for (const other of marks) {
        const beside = other.x - bar / 2 < place.right && other.x + bar / 2 > place.left;
        if (beside && other.value < 0 === under) y = under ? Math.max(y, other.y) : Math.min(y, other.y);
      }
      if (Math.abs(y - mark.y) > REACH) continue;
    } else {
      const before = marks[marks.indexOf(mark) - 1];
      const falls = mark === latest && mark !== best && before !== undefined && before.y < mark.y;
      under = (mark === worst && mark !== best) || falls;
    }
    const box = { ...place, top: under ? y + 4 : y - 20, bottom: under ? y + 20 : y - 4 };
    if (box.top < 0 || box.bottom > height + (zero === null ? 0 : 4) || taken.some((other) => touch(box, other))) continue;
    taken.push(box);
    labels.push({ text, x: round(place.x), y: round(under ? y + 17 : y - 8), anchor: place.anchor });
  }
  return labels;
}

/** Every name under its point, or only the first and the last when there is no room for all of them. */
function axisOf(points: Chart["points"], across: readonly number[], step: number, width: number, y: number): Label[] {
  const all = points.every(({ label }) => textWidth(label) + 4 <= step);
  return points.flatMap(({ label }, index) => {
    if (label === "" || !(all || index === 0 || index === points.length - 1)) return [];
    const { x, anchor } = within(label, across[index]!, width);
    return [{ text: label, x: round(x), y, anchor }];
  });
}

export function drawChart(chart: Chart, width: number): Drawing {
  const { form, points } = chart;
  const measured = points.flatMap(({ value }) => (value === null ? [] : [value]));
  const [low, high] = domain(form, measured.length > 0 ? measured : [0]);
  const plot = HEIGHT[form];
  // Room for a label under the lowest: a line has one there, unless it stays well above zero.
  const lowest = Math.min(...measured);
  const under = low < 0 || (form === "line" && (low !== 0 || (lowest / high) * (plot - ROOM) < ROOM));
  const bottom = under ? plot - ROOM : plot - 1;
  const yOf = (value: number) => ROOM + ((high - value) / (high - low)) * (bottom - ROOM);
  const zero = low <= 0 && high >= 0 ? yOf(0) : null;

  const step = form === "bars" ? width / Math.max(1, points.length) : (width - 2 * EDGE) / Math.max(1, points.length - 1);
  const at = (index: number) =>
    form === "bars" ? step * (index + 0.5) : points.length === 1 ? width / 2 : EDGE + step * index;
  const across = points.map((_, index) => round(at(index)));
  const marks = points.flatMap(({ value }, index) => (value === null ? [] : [{ index, value, x: across[index]!, y: yOf(value) }]));

  const bar = Math.max(1, Math.min(BAR.width, step - BAR.gap));
  const bars =
    form !== "bars" || zero === null
      ? []
      : marks.map(({ value, x, y }) => {
          // A value that is not zero can always be seen.
          const end = value === 0 ? zero - 1 : value > 0 ? Math.min(y, zero - BAR.least) : Math.max(y, zero + BAR.least);
          return { path: barPath(x, bar, zero, end), gain: value > 0 };
        });

  const pieces: Mark[][] = [];
  if (form === "line") {
    for (const [n, mark] of marks.entries()) {
      if (marks[n - 1]?.index === mark.index - 1) pieces.at(-1)!.push(mark);
      else pieces.push([mark]);
    }
  }
  const last = marks.at(-1);
  return {
    height: plot + ROOM,
    across,
    zero: zero === null ? null : round(zero),
    marks,
    bars,
    lines: pieces.filter((p) => p.length > 1).map((p) => `M${p.map(({ x, y }) => `${round(x)} ${round(y)}`).join("L")}`),
    dots: pieces.flatMap((p) => (p.length === 1 ? p : [])).concat(form === "line" && last && pieces.at(-1)!.length > 1 ? [last] : []),
    labels: labelsOf(chart, marks, zero, width, plot, bar),
    axis: axisOf(points, across, step, width, plot + 17),
  };
}

/** The point nearest to `x`, also one that was not measured. */
export function pointAt({ form, points }: Chart, x: number, width: number): number | null {
  if (points.length === 0) return null;
  const step = form === "bars" ? width / points.length : (width - 2 * EDGE) / Math.max(1, points.length - 1);
  const index = form === "bars" ? Math.floor(x / step) : Math.round((x - EDGE) / step);
  return Math.max(0, Math.min(points.length - 1, index));
}
