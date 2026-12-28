import { describe, expect, it } from "vitest";
import type { OlderMessage } from "../../contract";
import { groupTurns } from "./fold";
import { olderItems } from "./older";
import { parseRoute, pictureHref } from "./router";

const says = (id: number, at: number, from: OlderMessage["from"], text: string, pictures: OlderMessage["pictures"] = []): OlderMessage =>
  ({ id: String(id), at, from, text, pictures });
const short = (messages: OlderMessage[]) => olderItems(messages).map((item) => [item.type, item.key, "body" in item ? item.body : null]);
const LONG = "One line of a long text that the bot wrote. ".repeat(20).trim();

describe("messages from before the log", () => {
  it("are questions, answers and notes, by who wrote them", () => {
    const items = olderItems([says(1, 10, "owner", "A"), says(2, 20, "guest", "B"), says(3, 30, "session", "C"), says(4, 40, "bot", "D")]);
    expect(items.map((item) => item.type)).toEqual(["said", "said", "answer", "note"]);
    expect(items[0]).toMatchObject({ actor: "owner", automated: false, body: "A", ts: 10, old: "1" });
    expect(items[1]).toMatchObject({ actor: "guest" });
    // None of them is ever news, and no answer of then can be branched from.
    expect(items.every(({ id }) => id === 0)).toBe(true);
    expect(items[2]).toMatchObject({ messageId: null });
  });

  it("put the pieces of one answer together, and keep its key when an earlier page adds one", () => {
    const pieces = [says(1, 100, "session", "First"), says(2, 101, "session", "second"), says(3, 125, "session", "third")];
    expect(short(pieces)).toEqual([["answer", "old:3", "First\nsecond\nthird"]]);
    expect(short(pieces.slice(1))).toEqual([["answer", "old:3", "second\nthird"]]);
    // Two answers, each its own.
    expect(short([says(1, 100, "session", "One"), says(2, 200, "session", "Two")])).toHaveLength(2);
    // The time between two pieces counts, not that since the first.
    const slow = Array.from({ length: 5 }, (_, n) => says(n, 100 + 20 * n, "session", String(n)));
    expect(short(slow)).toEqual([["answer", "old:4", "0\n1\n2\n3\n4"]]);
  });

  it("take a long text of the bot for a prompt only when an answer follows", () => {
    const asked = [says(1, 10, "bot", LONG), says(2, 60, "session", "Done")];
    expect(olderItems(asked)[0]).toMatchObject({ type: "said", automated: true, actor: "system" });
    expect(groupTurns(olderItems(asked))).toHaveLength(1);
    expect(olderItems([says(1, 10, "bot", LONG)])[0]!.type).toBe("note");
    expect(olderItems([says(1, 10, "bot", "Merged"), says(2, 60, "session", "Done")])[0]!.type).toBe("note");
  });

  it("join notes of the bot only when the first was full", () => {
    const full = "x".repeat(1900);
    expect(short([says(1, 10, "bot", full), says(2, 11, "bot", "rest"), says(3, 60, "session", "Done")])).toEqual([
      ["said", "old:2", `${full}\nrest`], ["answer", "old:3", "Done"],
    ]);
    expect(short([says(1, 10, "bot", "Merged"), says(2, 11, "bot", "Closed")])).toHaveLength(2);
  });

  it("show pictures where they were posted", () => {
    const pictures = [{ at: 0, width: 4, height: 3 }];
    const items = olderItems([says(1, 10, "owner", "Look", pictures), says(2, 20, "bot", "Before", pictures), says(3, 21, "session", "Text", pictures)]);
    expect(items.map(({ type, key }) => [type, key])).toEqual([
      ["said", "old:1"], ["files", "old:2:files"], ["files", "old:3:files"], ["answer", "old:3"],
    ]);
    expect(new Set(items.map(({ key }) => key)).size).toBe(4);
  });
});

describe("the address of a picture", () => {
  it("is by its event, or by its message from before the log", () => {
    for (const place of [{ event: 41, at: 0 }, { event: "900000000000000123", at: 2 }]) {
      expect(parseRoute(pictureHref("9", place))).toMatchObject({ page: "thread", id: "9", picture: place });
    }
  });
  it.each(["old-", "old-1", "old-x.1", "-1.1", "0.", "old-1.1.1", "1.1x"])("is nothing when it is not one: %s", (text) => {
    expect(parseRoute(`#/thread/9?picture=${text}`)).toMatchObject({ picture: null });
  });
});
