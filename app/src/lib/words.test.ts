import { describe, expect, it } from "vitest";
import type { OlderMessage, ThreadEvent } from "../../contract";
import cases from "../../fixtures/search-cases.json";
import { foldThread, PURGED_TEXT, type ViewItem } from "./fold";
import { olderItems } from "./older";
import { folded, placesOf, wordsIn } from "./words";

// The same cases as scripts/test_search.py: what the bot finds has to be what is on the screen.

const cut = (text: string, spans: [number, number][]): string[] => spans.map(([from, to]) => text.slice(from, to));

describe("folding", () => {
  it.each(cases.fold)("%j is %j", (text, expected) => expect(folded(text!).text).toBe(expected));
  it.each(cases.finds)("$words in $text", ({ text, words, marked }) => {
    expect(cut(text, placesOf(text, words))).toEqual(marked);
  });
  it.each(cases.questions)("asked with %j", (question, expected) => expect(wordsIn(question as string)).toEqual(expected));
  it("keeps every place inside the text", () => {
    const text = "Één 🌊 **ĳs** o\u0308 \u0000 x";
    const { from, to } = folded(text);
    from.forEach((at, n) => expect(at < to[n]! && to[n]! <= text.length && (n === 0 || at >= from[n - 1]!)).toBe(true));
  });
});

/** The words of somebody, as they stand on the screen. */
function said(item: ViewItem): { id: number; who: string; text: string }[] {
  if ("body" in item && item.body === PURGED_TEXT) return [];
  const as = (who: string, ...parts: (string | null)[]) => [{ id: item.id, who, text: parts.filter((part) => part?.trim()).join("\n") }];
  if ("body" in item && item.type !== "card" && item.type !== "files" && !item.body.trim() && item.type !== "said" && item.type !== "answer") return [];
  switch (item.type) {
    case "said":
      if (item.automated || item.cancelled || (!item.body.trim() && item.attachments.length === 0)) return [];
      return as(item.actor === "owner" && !item.unattributed && !item.testWebhook ? "owner" : "guest", item.body, ...item.attachments);
    case "answer": return as("session", item.body, item.errorText);
    case "note": return as("bot", item.body);
    case "card": return as("bot", item.title, item.body, ...item.fields.flat());
    case "files": return as("bot", item.body, ...item.files.map((file) => file.title ?? file.name));
    default: return [];
  }
}

describe("what a conversation says now", () => {
  it.each(cases.threads)("$name", (thread) => {
    const events = (thread as unknown as { public: ThreadEvent[] }).public;
    expect(foldThread(events).flatMap(said)).toEqual(thread.said);
  });
  it.each(cases.pieces)("before the log: $name", ({ messages, joined }) => {
    const given = messages.map((m) => ({ ...m, pictures: Array.from({ length: m.pictures }, (_, at) => ({ at, width: 1, height: 1 })) }));
    const items = olderItems(given as unknown as OlderMessage[]);
    expect(items.flatMap((item) => ("body" in item && item.body ? [item.body] : []))).toEqual(joined.map(({ text }) => text));
  });
});
