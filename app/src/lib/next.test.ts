import { describe, expect, it } from "vitest";
import type { WaitingItem } from "../../contract";
import { NOW } from "../../fixtures/build";
import { busyHome, emptyHome } from "../../fixtures/home";
import { nextUp } from "./next";
import { groupSessions } from "./sessions";

const [some] = busyHome.waiting.filter((item) => item.kind === "choice_pick");
const asks = (id: string | null, title: string, since: number | null): WaitingItem => ({ ...some!, key: `k${title}`, thread_id: id, title, since });
const home = (...waiting: WaitingItem[]) => ({ ...emptyHome, generated_at: NOW, waiting });
const done = (...those: [string, number][]) => new Map(those);

describe("what comes next", () => {
  it("is the first in the list you see", () => {
    const [entry] = groupSessions(busyHome).inbox;
    expect(nextUp(busyHome, done())!.id).toBe(entry!.waiting[0]!.thread_id);
    expect(nextUp(home(), done())).toBeNull();
  });
  it("leaves out what was dealt with, until the bot says it asks again", () => {
    const page = home(asks("1", "one", NOW - 10), asks("2", "two", NOW - 20));
    expect(nextUp(page, done(["1", NOW - 5]))!.id).toBe("2");
    expect(nextUp(page, done(["1", NOW - 5], ["2", NOW - 4]))).toBeNull();
    // It answered since.
    expect(nextUp(page, done(["1", NOW - 15]))!.id).toBe("1");
    // The bot had a minute to know better.
    expect(nextUp(page, done(["1", NOW - 5]).set("2", NOW))).toBeNull();
    expect(nextUp({ ...page, generated_at: NOW + 60 }, done(["1", NOW - 5]))!.id).toBe("1");
  });
  it("keeps what is on the screen while that still waits", () => {
    const page = home(asks("1", "one", NOW - 10), asks("2", "two", NOW - 20));
    expect(nextUp(page, done(), { id: "2", title: "two" })!.id).toBe("2");
    expect(nextUp(page, done(), { id: "3", title: "three" })!.id).toBe("1");
  });
});
