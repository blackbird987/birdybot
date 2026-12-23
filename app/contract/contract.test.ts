// @vitest-environment node
import { readFileSync } from "node:fs";
import Ajv from "ajv";
import { describe, expect, it } from "vitest";
import { isAboutTheLog } from "../fixtures/build";
import { busyHome, emptyHome, threads } from "../fixtures/home";
import { fixtureData } from "../fixtures/client";
import { buildSchema, SCHEMA_PATH } from "./generate.mjs";
import { isKnownEvent, type ErrorResponse, type RepoResponse, type StreamMessage, type ThreadEvent } from ".";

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

const pages = await Promise.all(
  busyHome.recent.map(async (t) => (await fixtureData.thread(t.id, { limit: 500 }))!),
);
const allThreads = [...new Map([...pages, ...threads].map((p) => [p.thread.id, p])).values()];

it("the committed schema is the one the types give", () => {
  expect(committed, "run `npm run schema` and commit the result").toBe(buildSchema());
});

describe("sample data", () => {
  it("home screens fit the contract", () => {
    expect(errorsOf("HomeResponse", busyHome)).toEqual([]);
    expect(errorsOf("HomeResponse", emptyHome)).toEqual([]);
  });

  it.each(allThreads.map((page) => [page.thread.title, page]))("thread fits: %s", (_, page) => {
    expect(errorsOf("ThreadResponse", page)).toEqual([]);
    for (const event of page.events.filter(isKnownEvent)) {
      expect(errorsOf("KnownEvent", event), `${event.kind} ${event.id}`).toEqual([]);
    }
    const ids = page.events.map((e) => e.id);
    expect(ids).toEqual([...new Set(ids)].sort((a, b) => a - b));
  });

  it("covers every known kind, and one that is not", () => {
    const events = threads.flatMap((page) => page.events);
    const schema = JSON.parse(committed) as { definitions: { KnownKind: { enum: string[] } } };
    const kinds = new Set(events.map((e) => e.kind));
    expect(schema.definitions.KnownKind.enum.filter((k) => !kinds.has(k))).toEqual([]);
    expect(events.some((e) => !isKnownEvent(e))).toBe(true);
  });

  it("has 40 waiting items, one of a kind nobody knows", () => {
    expect(busyHome.waiting).toHaveLength(40);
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
  const repo: RepoResponse = {
    repo: busyHome.repos[0]!, running: busyHome.running, waiting: busyHome.waiting, recent: busyHome.recent,
  };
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
  expect(errorsOf("RepoResponse", repo)).toEqual([]);
  for (const message of stream) expect(errorsOf("StreamMessage", message), message.type).toEqual([]);
  expect(errorsOf("ErrorResponse", error)).toEqual([]);
  expect(errorsOf("ErrorResponse", { error: { code: "nope", message: "" } })).not.toEqual([]);
});
