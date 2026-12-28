// @vitest-environment node
import { readFileSync } from "node:fs";
import Ajv from "ajv";
import { describe, expect, it } from "vitest";
import { isAboutTheLog } from "../fixtures/build";
import { busyHome, emptyHome, summaries, threads } from "../fixtures/home";
import { fixtureData } from "../fixtures/client";
import { buildSchema, SCHEMA_PATH } from "./generate.mjs";
import { isKnownEvent, type ErrorResponse, type FamilyPage, type StreamMessage, type ThreadEvent } from ".";

const committed = readFileSync(SCHEMA_PATH, "utf8");
const ajv = new Ajv({ allErrors: true, allowUnionTypes: true });
ajv.addSchema(JSON.parse(committed), "contract");

function errorsOf(type: string, value: unknown): string[] {
  const validate = ajv.getSchema(`contract#/definitions/${type}`);
  if (!validate) throw new Error(`no ${type} in the schema`);
  // Through JSON, because that is how it will arrive.
  return validate(JSON.parse(JSON.stringify(value)))
    ? []
    : (validate.errors ?? []).map((e) => `${e.instancePath} ${e.message}`);
}

const allThreads = await Promise.all(
  summaries.map(async (t) => (await fixtureData.thread(t.id, { limit: 500 }))!),
);

it("the committed schema is the one the types give", () => {
  expect(committed, "run `npm run schema` and commit the result").toBe(buildSchema());
});

describe("sample data", () => {
  it("home screens fit the contract", () => {
    expect(errorsOf("HomeResponse", busyHome)).toEqual([]);
    expect(errorsOf("HomeResponse", emptyHome)).toEqual([]);
  });

  it("every thread fits, and there is one of each", () => {
    expect(new Set(summaries.map((t) => t.id)).size).toBe(summaries.length);
    for (const page of allThreads) {
      const name = page.thread.title;
      expect(errorsOf("ThreadResponse", page), name).toEqual([]);
      for (const event of page.events.filter(isKnownEvent)) {
        expect(errorsOf("KnownEvent", event), `${name}: ${event.kind} ${event.id}`).toEqual([]);
      }
      const ids = page.events.map((e) => e.id);
      expect(ids, name).toEqual([...new Set(ids)].sort((a, b) => a - b));
    }
  });

  it.each(busyHome.repos.map((r) => r.name))("project fits: %s", async (name) => {
    const page = (await fixtureData.repo(name))!;
    expect(errorsOf("RepoResponse", page)).toEqual([]);
    let { cursor } = page.archive;
    let count = page.archive.entries.length;
    while (cursor !== null) {
      const older = (await fixtureData.archive(name, cursor))!;
      expect(errorsOf("ArchivePage", older)).toEqual([]);
      count += older.entries.length;
      cursor = older.cursor;
    }
    expect(count).toBe(page.archive.count);
  });

  it("a family's done members come in pages, all of them once", async () => {
    for (const { parent, counts, done } of busyHome.families) {
      expect(done.reduce((sum, d) => sum + d.count, 0)).toBe(counts.done);
      const ids: string[] = [];
      let cursor: string | null = null;
      do {
        const page: FamilyPage = (await fixtureData.family(parent.id, { cursor }))!;
        expect(errorsOf("FamilyPage", page)).toEqual([]);
        ids.push(...page.members.map((m) => m.id));
        cursor = page.cursor;
      } while (cursor !== null);
      expect(new Set(ids).size).toBe(ids.length);
      expect(ids).toHaveLength(counts.done);
    }
  });

  it("covers every known kind, and one that is not", () => {
    const events = threads.flatMap((page) => page.events);
    const schema = JSON.parse(committed) as { definitions: { KnownKind: { enum: string[] } } };
    const kinds = new Set(events.map((e) => e.kind));
    expect(schema.definitions.KnownKind.enum.filter((k) => !kinds.has(k))).toEqual([]);
    expect(events.some((e) => !isKnownEvent(e))).toBe(true);
  });

  it("has 45 waiting items, one of a kind nobody knows", () => {
    expect(busyHome.waiting).toHaveLength(45);
    expect(emptyHome.waiting).toHaveLength(0);
  });

  it("what is about the log itself carries no thread, everything else does", () => {
    for (const { thread, events } of allThreads) {
      for (const e of events) expect(e.thread_id).toBe(isAboutTheLog(e.kind) ? "" : thread.id);
    }
  });
});

describe("the strict schema", () => {
  const malformed = {
    id: 1, ts: 1, thread_id: "1", kind: "progress", actor: "bot", source: "",
    message_id: null, instance_id: null, body: "", data: {},
  };

  it("catches a malformed known event that the open one lets through", () => {
    expect(errorsOf("ThreadEvent", malformed)).toEqual([]);
    expect(errorsOf("KnownEvent", malformed)).not.toEqual([]);
  });

  it("wants ids as strings and the cursor as a whole number", () => {
    const good = { ...malformed, data: { state: "started" } };
    expect(errorsOf("KnownEvent", good)).toEqual([]);
    expect(errorsOf("KnownEvent", { ...good, message_id: 12 })).not.toEqual([]);
    expect(errorsOf("KnownEvent", { ...good, id: 1.5 })).not.toEqual([]);
  });
});

it("the answers without sample data have a schema too", () => {
  const event: ThreadEvent = threads[0]!.events[0]!;
  const stream: StreamMessage[] = [
    { type: "hello", latest_id: 5 },
    { type: "event", event },
    { type: "live", thread_id: "1", live: null },
    { type: "home_changed" },
    { type: "resync", latest_id: 9 },
    { type: "heartbeat", ts: 1.5 },
    { type: "error", error: { code: "unavailable", message: "later" } },
  ];
  const error: ErrorResponse = { error: { code: "rate_limited", message: "slow down", retry_after: 3 } };
  for (const message of stream) expect(errorsOf("StreamMessage", message), message.type).toEqual([]);
  expect(errorsOf("ErrorResponse", error)).toEqual([]);
  expect(errorsOf("PairRequest", { code: "ABCD2345" })).toEqual([]);
  expect(errorsOf("PairResponse", { token: "t", name: "Phone" })).toEqual([]);
  expect(errorsOf("ErrorResponse", { error: { code: "nope", message: "" } })).not.toEqual([]);
  expect(errorsOf("ErrorResponse", { error: { code: "stale", message: "out of date" } })).toEqual([]);
});

it("what is sent has a schema too", () => {
  const id = "0123456789abcdef";
  expect(errorsOf("SayRequest", { id, text: "Go on" })).toEqual([]);
  expect(errorsOf("SayRequest", { id: "short", text: "Go on" })).not.toEqual([]);
  expect(errorsOf("SayRequest", { id })).not.toEqual([]);
  expect(errorsOf("PickRequest", { id, button: "choice:q-1:0" })).toEqual([]);
  expect(errorsOf("PickRequest", { id: `${id} `, button: "choice:q-1:0" })).not.toEqual([]);
  expect(errorsOf("ActionRequest", { id, action: "merge", target: "t-1" })).toEqual([]);
  expect(errorsOf("ActionRequest", { id, action: "branch", target: "t-1", message_id: "900000000000000001" })).toEqual([]);
  expect(errorsOf("ActionRequest", { id, action: "merge" })).not.toEqual([]);
  expect(errorsOf("ActionRequest", { id, action: "release", target: "t-1" })).not.toEqual([]);
  expect(errorsOf("ItemActionRequest", { id, key: "deploy:mill:v1", action: "deploy", stamp: "ab12" })).toEqual([]);
  expect(errorsOf("ItemActionRequest", { id, key: "deploy:mill:v1", action: "merge" })).not.toEqual([]);
  expect(errorsOf("HoldAnswerRequest", { id, hold: "h-1", choice: "not_secret" })).toEqual([]);
  expect(errorsOf("HoldAnswerRequest", { id, hold: "h-1", choice: "maybe" })).not.toEqual([]);
  expect(errorsOf("SentResponse", { state: "held", at: null, question: { hold: "h-1", text: "Is it?", choices: ["secret"] } })).toEqual([]);
  expect(errorsOf("SentResponse", { state: "sent" })).not.toEqual([]);
  expect(errorsOf("SentResponse", { state: "lost", at: null })).not.toEqual([]);
  const row = { kind: "row", card: "scans", row: "scan 1/2" };
  expect(errorsOf("StartRequest", { id, text: "Add the week", about: { kind: "page" } })).toEqual([]);
  expect(errorsOf("StartRequest", { id, text: "Why this one?", about: row })).toEqual([]);
  expect(errorsOf("StartRequest", { id, text: "Why this one?", about: { kind: "row", card: "scans" } })).not.toEqual([]);
  expect(errorsOf("StartResponse", { state: "sent", at: 1, question: null, thread_id: "900000000000000001" })).toEqual([]);
  expect(errorsOf("StartResponse", { state: "sent", at: 1, question: null })).not.toEqual([]);
});
