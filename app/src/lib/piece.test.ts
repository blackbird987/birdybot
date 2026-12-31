import { describe, expect, it } from "vitest";
import type { OlderResponse, ThreadResponse } from "../../contract";
import { ANSWER_THREAD } from "../../fixtures/families";
import { bot, conversation, oldId } from "../test-place";
import { isContent } from "./fold";
import { above, below, itemAt, joined, type More, type Piece, pieceItems, pieceOfLog, pieceOfOld, touches, withLog, withOld } from "./piece";

const T = ANSWER_THREAD;

/** The piece around a place, and how to make it grow. */
async function around(of: ReturnType<typeof conversation>, place: number | string, sizes: { size: number; page: number }) {
  const { state, data } = bot(of, sizes);
  const newest = async () => (await data.thread(T, { apart: true, limit: 100 }))!;
  const read = (await newest()).latest_id;
  let piece = (typeof place === "number"
    ? pieceOfLog((await data.thread(T, { around: place }))!)
    : pieceOfOld((await data.older(T, { around: place }))!, read))!;
  const grow = async (ask: More | null, end: "above" | "below") => {
    if (!ask) return false;
    piece = ask.log ? withLog(piece, (await data.thread(T, ask.log))!, end) : withOld(piece, (await data.older(T, ask.old))!, end);
    return true;
  };
  return {
    state, newest,
    now: () => piece,
    up: () => grow(above(piece, true), "above"),
    down: () => grow(below(piece), "below"),
    texts: async () => textsOf(piece, await newest()),
  };
}
const textsOf = (piece: Piece, newest: ThreadResponse) =>
  pieceItems(piece, newest).flatMap((item) => (isContent(item) ? [item.body] : item.type === "line" ? [item.text] : []));

describe("a piece of a conversation", () => {
  it.each([
    ["in the log", 12, 0], ["at its first", 1, 0], ["from before the log", 0, 14], ["the last from before it", 0, 30], ["the very first", 0, 1],
  ])("grows at both ends to the whole of it, every message once and in order: %s", async (_name, log, old) => {
    for (const [size, page] of [[1, 1], [4, 3], [7, 10], [50, 50]] as const) {
      const of = conversation(30, 40);
      const it = await around(of, log ? of.event(log) : oldId(old), { size, page });
      expect(await it.texts()).toContain(log ? `Log ${log}.` : `Old ${old}.`);
      for (let turn = 0; turn < 200; turn += 1) {
        const before = await it.texts();
        const grew = [await it.up(), !touches(it.now(), await it.newest()) && (await it.down())];
        const after = await it.texts();
        // What was there is still there, as one stretch.
        const start = after.indexOf(before[0]!);
        expect(after.slice(start, start + before.length)).toEqual(before);
        if (!grew.includes(true)) break;
      }
      const texts = await it.texts();
      expect(new Set(texts).size).toBe(texts.length);
      const rest = joined(it.now(), await it.newest()).events.map(({ body }) => body);
      expect(rest.at(-1)).toBe("Log 40.");
      expect([...new Set([...texts, ...rest])]).toEqual(of.all());
    }
  });

  it("only touches the newest page when nothing is between them", async () => {
    const of = conversation(0, 40);
    const it = await around(of, of.event(10), { size: 5, page: 6 });
    expect(touches(it.now(), await it.newest())).toBe(false);
    while (!touches(it.now(), await it.newest())) await it.down();
    const page = joined(it.now(), await it.newest());
    const from = page.events[0]!.body;
    expect(page.events.map(({ body }) => body)).toEqual(of.all().slice(of.all().indexOf(from)));
    expect(page.has_earlier).toBe(true);
    // One from before the log does not, as long as there can be something after it.
    const early = await around(conversation(30, 3), oldId(3), { size: 5, page: 6 });
    expect(touches(early.now(), await early.newest())).toBe(false);
  });

  it("shows what is so now: later changes count, and what came later does not", async () => {
    const of = conversation(0, 30);
    const at = of.event(6);
    of.r.add(1, "edit", "Log 6, but better.", {}, { msg: 9006 });
    const it = await around(of, at, { size: 5, page: 4 });
    const texts = await it.texts();
    expect(texts).toContain("Log 6, but better.");
    expect(texts).not.toContain("Log 6.");
    expect(texts).not.toContain("Log 30.");
    // One that comes in while it is on the screen is heard from the newest page.
    of.r.add(1, "edit", "Log 6, the last.", {}, { msg: 9006 });
    expect(await it.texts()).toContain("Log 6, the last.");
  });

  it("says where something can be missing", async () => {
    const it = await around(conversation(6, 4), oldId(5), { size: 4, page: 4 });
    it.state.hole = true;
    await it.down();
    await it.down();
    expect(await it.texts()).toEqual(["Old 3.", "Old 4.", "Old 5.", "Old 6.", "Log 1.", "Log 2.", "Log 3.", "Log 4."]);
    const holed = await around(conversation(8, 4), oldId(5), { size: 4, page: 4 });
    holed.state.hole = true;
    await holed.down();
    await holed.down();
    expect(await holed.texts()).toEqual([
      "Old 3.", "Old 4.", "Old 5.", "Old 6.", "Old 7.", "Old 8.", "Messages may be missing here", "Log 1.", "Log 2.", "Log 3.", "Log 4.",
    ]);
  });

  it("is not made of the answer of a bot that does not know places", async () => {
    const { state, data } = bot(conversation(20, 20));
    state.knowsPlaces = false;
    expect(pieceOfLog((await data.thread(T, { around: 60_001 }))!)).toBeNull();
    expect(pieceOfOld((await data.older(T, { around: oldId(2) })) as OlderResponse, 0)).toBeNull();
  });
});

describe("the item at a place", () => {
  it("is the one that holds it, and else the one next to it", async () => {
    const of = conversation(6, 6);
    const { data } = bot(of);
    const old = pieceOfOld((await data.older(T, { around: oldId(4) }))!, 0)!;
    const log = pieceOfLog((await data.thread(T, { around: of.event(3) }))!)!;
    const items = pieceItems({ ...old, log: log.log }, (await data.thread(T, {}))!);
    const text = (place: number | string) => {
      const item = itemAt(items, place);
      return item && isContent(item) ? item.body : null;
    };
    expect(text(oldId(4))).toBe("Old 4.");
    expect(text(of.event(3))).toBe("Log 3.");
    expect(text(of.event(5) - 1)).toBe("Log 4.");
    expect(text(1)).toBe("Log 1.");
    expect(text("12")).toBeNull();
  });
});
