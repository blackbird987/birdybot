import { describe, expect, it } from "vitest";
import { backAt, backWhen, laterOptions, momentOf, ownTime, whenShort } from "./later";

/** In the time of the machine the tests run on, like the app does it. */
const on = (day: number, hour: number, minute = 0) => new Date(2026, 10, day, hour, minute).getTime() / 1000;
const names = (now: number) => laterOptions(now).map(({ name }) => name);

describe("when something can come back", () => {
  it("offers an hour, tonight and tomorrow morning", () => {
    expect(laterOptions(on(12, 14, 5))).toEqual([
      { name: "In 1 hour", until: on(12, 15, 5) },
      { name: "Tonight", until: on(12, 20) },
      { name: "Tomorrow morning", until: on(13, 9) },
    ]);
  });

  it("leaves tonight out from seven in the evening", () => {
    expect(names(on(12, 18, 59))).toContain("Tonight");
    expect(names(on(12, 19))).toEqual(["In 1 hour", "Tomorrow morning"]);
  });

  it("means the morning that comes when it is still night", () => {
    expect(laterOptions(on(13, 0)).at(-1)).toEqual({ name: "This morning", until: on(13, 9) });
    expect(laterOptions(on(13, 3, 59)).at(-1)).toEqual({ name: "This morning", until: on(13, 9) });
    expect(laterOptions(on(13, 4)).at(-1)).toEqual({ name: "Tomorrow morning", until: on(14, 9) });
  });

  it("goes over the end of a month", () => {
    expect(laterOptions(on(30, 22)).at(-1)!.until).toBe(new Date(2026, 11, 1, 9).getTime() / 1000);
  });

  it("is always later than now, and in whole seconds", () => {
    for (let hour = 0; hour < 24; hour++) {
      const now = on(12, hour, 30) + 0.25;
      for (const { until } of laterOptions(now)) {
        expect(until).toBeGreaterThan(now);
        expect(Number.isInteger(until)).toBe(true);
      }
    }
  });
});

describe("saying when something is back", () => {
  it("names the day only when it is another one", () => {
    const now = on(12, 14); // a Thursday
    expect(backAt(on(12, 20), now)).toBe("at 20:00");
    expect(backAt(on(13, 9), now)).toBe("tomorrow at 09:00");
    expect(backAt(on(15, 9), now)).toBe("Sunday at 09:00");
    expect(backAt(on(24, 9), now)).toBe("24 Nov at 09:00");
  });
});

describe("a time of your own", () => {
  const now = on(12, 14, 30);

  it("starts at a morning that is not offered yet, in the time of this device", () => {
    expect(ownTime(now)).toEqual({ first: "2026-11-14T09:00", min: "2026-11-12T14:31", max: "2026-11-26T14:30" });
    expect(momentOf(ownTime(now).first, now)).toBe(on(14, 9));
  });

  it("is at most two weeks away, and still to come", () => {
    expect(momentOf("2026-11-26T14:30", now)).toBe(on(26, 14, 30));
    for (const wrong of ["2026-11-26T14:31", "2026-11-12T14:30", "2025-01-01T09:00", "", "soon"]) expect(momentOf(wrong, now), wrong).toBeNull();
  });

  it("says it when something is back sooner on a short list", () => {
    const { until, short } = whenShort(now);
    expect(backWhen({ until: until!, short }, now)).toBe("when your list is short, at the latest 26 Nov at 14:30");
    expect(backWhen({ until: on(12, 20), short: false }, now)).toBe("at 20:00");
    expect(backWhen({ until: on(12, 20), short: true }, now)).toBe("when your list is short, at the latest 20:00");
  });
});
