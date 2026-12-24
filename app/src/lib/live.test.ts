import { describe, expect, it, vi } from "vitest";
import { NOW } from "../../fixtures/build";
import { livePage, RESULTS_REPO } from "../../fixtures/live";
import type { LiveCardHead, LiveChart } from "../../contract";
import { type Drawing, drawChart, pointAt, textWidth, valueText } from "./chart";
import { since, span } from "./format";
import { cardAge, isStale, staleText } from "./live";

const WIDTH = 334;
const chart = (form: LiveChart["form"], values: (number | null)[], more: Partial<LiveChart> = {}) => ({
  form, prefix: "", suffix: "", decimals: null, points: values.map((value, n) => ({ label: `d${n + 1}`, value })), ...more,
});
const draw = (...args: Parameters<typeof chart>): Drawing => drawChart(chart(...args), WIDTH);
const texts = (drawing: Drawing) => drawing.labels.map((l) => l.text);
/** Every coordinate in a path. */
const numbers = (path: string) => (path.match(/-?[\d.]+/g) ?? []).map(Number);

function expectInside({ height, labels, axis, bars, lines, marks }: Drawing, width = WIDTH) {
  for (const { text, x, y, anchor } of [...labels, ...axis]) {
    const left = x - (anchor === "start" ? 0 : anchor === "end" ? textWidth(text) : textWidth(text) / 2);
    if (textWidth(text) <= width) {
      expect(left, text).toBeGreaterThanOrEqual(0);
      expect(left + textWidth(text), text).toBeLessThanOrEqual(width);
    }
    expect(y).toBeGreaterThan(8);
    expect(y).toBeLessThanOrEqual(height);
  }
  for (const path of [...bars.map((b) => b.path), ...lines]) {
    expect(path).not.toContain("NaN");
    for (const n of numbers(path)) expect(Number.isFinite(n)).toBe(true);
  }
  for (const { x, y } of marks) {
    expect(x).toBeGreaterThanOrEqual(0);
    expect(x).toBeLessThanOrEqual(width);
    expect(y).toBeGreaterThanOrEqual(0);
    expect(y).toBeLessThanOrEqual(height);
  }
}

describe("a chart", () => {
  it("has losses under the zero line and gains over it", () => {
    const drawing = draw("bars", [10, -5, 20, -10, 5]);
    expect(drawing.bars.map((b) => b.gain)).toEqual([true, false, true, false, true]);
    for (const { value, y } of drawing.marks) expect(Math.sign(drawing.zero! - y)).toBe(Math.sign(value));
    // One axis: twice the value is twice the height.
    const size = (index: number) => Math.abs(drawing.zero! - drawing.marks[index]!.y);
    expect(size(2)).toBeCloseTo(2 * size(0), 1);
    expect(size(3)).toBeCloseTo(size(0), 1);
    expectInside(drawing);
  });

  it("names only the latest, the best and the worst", () => {
    expect(texts(draw("bars", [10, -5, 20, -10, 5], { prefix: "$" })).sort()).toEqual(["+$20", "+$5", "\u2212$10"].sort());
    expect(texts(draw("line", [1, 2, 9, 3, 4]))).toHaveLength(3);
    // The latest is the best here.
    expect(texts(draw("bars", [3, 1, 9]))).toEqual(["9", "1"]);
  });

  it("draws nothing where nothing was measured, which is not zero", () => {
    const bars = draw("bars", [4, null, 0, 3]);
    expect(bars.across).toHaveLength(4);
    expect(bars.marks.map((m) => m.index)).toEqual([0, 2, 3]);
    expect(bars.bars).toHaveLength(3);
    const line = draw("line", [4, 5, null, 6, null, 3, 4]);
    expect(line.lines).toHaveLength(2);
    // One alone, and the last one.
    expect(line.dots.map((d) => d.index)).toEqual([3, 6]);
    expectInside(line);
  });

  it.each([
    ["bars", [0, 0, 0]], ["line", [0, 0, 0]], ["bars", [7]], ["line", [7]], ["bars", [-7]], ["line", [-7]], ["bars", [5, 5, 5]], ["line", [5, 5, 5]],
    ["line", [-5, -5]], ["bars", [0]], ["line", [0]], ["bars", [null, 3]], ["line", [null, 3, null]], ["line", [1e15, -1e15]], ["bars", [1e-9, -1e-9]],
    ["line", [1000.1, 1000.2, 1000.15]], ["bars", [100, 0.001]],
  ] as const)("looks right with %s of %j", (form, values) => {
    const drawing = draw(form, [...values]);
    expectInside(drawing);
    expect(drawing.labels.length).toBeGreaterThan(0);
    // It never looks like nothing is there.
    for (const { path } of drawing.bars) {
      const end = Number(/Q\S+ (\S+)/.exec(path)![1]);
      expect(Math.abs(end - drawing.zero!)).toBeGreaterThanOrEqual(0.99);
    }
    if (form === "line") expect(drawing.lines.length + drawing.dots.length).toBeGreaterThan(0);
  });

  it("copes with no points, and with none that were measured", () => {
    for (const form of ["bars", "line"] as const) {
      for (const values of [[], [null, null]]) {
        const { marks, labels, lines, bars } = draw(form, values);
        expect([marks, labels, lines, bars].flat()).toEqual([]);
      }
    }
  });

  it("keeps everything inside and apart, also with as many points as there can be", () => {
    for (const form of ["bars", "line"] as const) {
      for (const width of [120, 334, 720]) {
        const values = Array.from({ length: 400 }, (_, n) => Math.sin(n / 9) * 1234.5);
        const drawing = drawChart(chart(form, values, { prefix: "$" }), width);
        expectInside(drawing, width);
        expect(drawing.axis.map((l) => l.text)).toEqual(["d1", "d400"]);
      }
    }
  });

  it("puts a name under every point when there is room", () => {
    expect(draw("bars", [1, 2, 3, 4, 5, 6, 7]).axis.map((l) => l.text)).toEqual(["d1", "d2", "d3", "d4", "d5", "d6", "d7"]);
  });

  it("finds the point under a finger, also one that was not measured", () => {
    for (const form of ["bars", "line"] as const) {
      const points = chart(form, [1, null, 3, 4]);
      const { across } = drawChart(points, WIDTH);
      expect(across.map((x) => pointAt(points, x, WIDTH))).toEqual([0, 1, 2, 3]);
      expect([-50, 0, WIDTH, WIDTH + 50].map((x) => pointAt(points, x, WIDTH))).toEqual([0, 0, 3, 3]);
      expect(pointAt(chart(form, []), 10, WIDTH)).toBeNull();
      expect(pointAt(chart(form, [1]), 300, WIDTH)).toBe(0);
    }
  });
});

it("writes a value with its sign only where there are losses", () => {
  const money = chart("bars", [12.4, -3, 0], { prefix: "$", decimals: 2 });
  expect([12.4, -3, 0, 1234.5].map((v) => valueText(v, money))).toEqual(["+$12.40", "\u2212$3.00", "$0.00", "+$1,234.50"]);
  const share = chart("line", [91.25], { suffix: "%" });
  expect([91.25, 7, 0.04567].map((v) => valueText(v, share))).toEqual(["91.25%", "7%", "0.0457%"]);
  // Rounded to nothing it is no loss any more.
  expect(valueText(-0.001, chart("bars", [-0.001], { decimals: 2 }))).toBe("0.00");
});

it("does not make a new format for every value: a chart writes them all again at each move", () => {
  const format = vi.spyOn(Intl, "NumberFormat");
  const long = chart("line", Array.from({ length: 400 }, (_, n) => n), { decimals: 3 });
  for (const { value } of long.points) valueText(value!, long);
  expect(format.mock.calls.length).toBeLessThanOrEqual(1);
  format.mockRestore();
});

describe("how old results are", () => {
  const head: LiveCardHead = { name: "a", title: "A", updated_at: NOW, every: 300, scope: "7 days", problem: null, stale: false };
  const old = (seconds: number, more: Partial<LiveCardHead> = {}) => ({ ...head, updated_at: NOW - seconds, ...more });

  it("is in words", () => {
    expect([20, 60, 300, 7200, 3 * 86_400].map(span)).toEqual(["20 s", "1 min", "5 min", "2 h", "3 days"]);
    expect([0, 240, 3 * 3600].map((s) => since(NOW - s, NOW))).toEqual(["just now", "4 min ago", "3 h ago"]);
    expect(cardAge(old(240), NOW)).toBe("7 days, 4 min ago");
    expect(cardAge(old(240, { scope: null }), NOW)).toBe("4 min ago");
    expect(cardAge({ ...head, scope: null, updated_at: null }, NOW)).toBe("");
    expect(staleText(old(3 * 3600), NOW)).toBe("Old: last update 3 h ago, normally every 5 min.");
  });

  it("is too old after two that did not come, and never for what was made once", () => {
    expect([0, 600, 601].map((s) => isStale(old(s), NOW))).toEqual([false, false, true]);
    // A minute between two is no reason to complain after two.
    expect([120, 180, 181].map((s) => isStale(old(s, { every: 60 }), NOW))).toEqual([false, false, true]);
    expect(isStale(old(90 * 86_400, { every: null }), NOW)).toBe(false);
    // The server knows better than a clock that is behind.
    expect(isStale(old(0, { stale: true }), NOW)).toBe(true);
  });

  it("agrees with the server's rule on the sample", () => {
    for (const card of livePage(RESULTS_REPO).cards) expect(isStale({ ...card, stale: false }, NOW), card.name).toBe(card.stale);
  });
});
