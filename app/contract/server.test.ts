// @vitest-environment node
import { readFileSync } from "node:fs";
import Ajv from "ajv";
import { describe, expect, it } from "vitest";
import { placesOf } from "../fixtures/home";
import { UPLOAD_TIMEOUT } from "../src/lib/client";
import { MAX_BYTES, MAX_CLIPS } from "../src/lib/clips";
import { foldThread } from "../src/lib/fold";
import { MAX_CHARS } from "../src/lib/outbox";
import { KINDS } from "../src/lib/recorder";
import { type Entry, type Groups, groupSessions, isFamilyActive, waitingGroup } from "../src/lib/sessions";
import { SCHEMA_PATH } from "./generate.mjs";
import {
  type AccountsResponse, type ActiveSessions, type ArchivePage, type BotSettings, type CodeResponse, type DevicesResponse, type ErrorResponse, type FamilyPage,
  type HomeResponse, isKnownEvent, type LatestResponse, type LivePageResponse, type LiveRowResponse, type OlderResponse, type Outcome, type ProjectFolders, type PushKeyResponse,
  type PushOffResponse, type PushResponse, type PushTestResponse, type PutOffResponse, type RepoResponse,
  type SearchResponse, type SentResponse, type StartResponse, type ThreadResponse,
} from ".";

/*
 * What the real server answers about an invented bot. `scripts/test_app_server.py
 * --write` makes the file and that harness fails when it is out of date, so
 * Python and these functions are held to the same cases.
 */
interface Answers {
  home: HomeResponse;
  repos: Record<string, RepoResponse>;
  archive: Record<string, ArchivePage[]>;
  /** What a project shows when it is opened on Home. */
  latest: Record<string, LatestResponse>;
  families: Record<string, FamilyPage>;
  threads: ThreadResponse[];
  errors: ErrorResponse[];
  sent: SentResponse[];
  /** A thread right after something was sent to it from here. */
  after_sending: ThreadResponse;
  live: Record<string, LivePageResponse>;
  live_rows: LiveRowResponse[];
  started: StartResponse[];
  /** Threads with work to merge, to discard or to stop, or with none of that. By what they are about. */
  with_actions: Record<string, ThreadResponse>;
  /** With two sessions put off, and one of those opened. */
  snoozed: { home: HomeResponse; thread: ThreadResponse };
  /** What the server takes of a message with voice, and how long it gives itself for it. */
  voice: { bytes: number; clips: number; kinds: string[]; upload_secs: number; hear_secs: number };
  /** A code made on a device that is in already, and who is in after it was used. */
  offer: CodeResponse;
  devices: DevicesResponse;
  settings: BotSettings;
  folders: ProjectFolders;
  /** One account that is out, before and while somebody signs in again. */
  accounts: AccountsResponse[];
  /** Where one of them wants its notifications, and a test the push service took and one it refused. */
  push: { key: PushKeyResponse; on: PushResponse; off: PushOffResponse; tests: PushTestResponse[] };
  /** Sessions that wait for a time, a job, a limit or each other, and some that asked long ago. */
  with_waits: { repo: RepoResponse; home: HomeResponse; threads: Record<string, ThreadResponse> };
  with_items: { home: HomeResponse; threads: Record<string, ThreadResponse> };
  /** A project that can go out whenever, and one whose deploy waits. */
  deploys: Record<string, RepoResponse>;
  outcomes: Outcome[];
  /** Several put off at once: which went, and which stayed and why. */
  sent_later: PutOffResponse;
  /** A thread with nothing in the log, one that went on after it began, and what was said in both before that. */
  with_older: { thread: ThreadResponse; started: ThreadResponse; pages: OlderResponse[]; around: ThreadResponse; older_around: OlderResponse };
  /** Some questions to the search, by what they are about. */
  search: Record<"names" | "project" | "short" | "nothing" | "many" | "session" | "reading", SearchResponse>;
}
const answers = JSON.parse(readFileSync(new URL("./server-answers.json", import.meta.url), "utf8")) as Answers;
const repos = Object.entries(answers.repos);

const ajv = new Ajv({ allErrors: true, allowUnionTypes: true });
ajv.addSchema(JSON.parse(readFileSync(SCHEMA_PATH, "utf8")), "contract");
function errorsOf(type: string, value: unknown): string[] {
  const validate = ajv.getSchema(`contract#/definitions/${type}`);
  if (!validate) throw new Error(`no ${type} in the schema`);
  return validate(value) ? [] : (validate.errors ?? []).map((e) => `${e.instancePath} ${e.message}`);
}

const entriesOf = ({ inbox, working, resting, pinned }: Groups): Entry[] => [...inbox, ...working, ...resting, ...pinned];
/** Every thread that shows among what is active. */
const activeIds = (entries: readonly Entry[]) =>
  new Set(entries.flatMap(({ key, family }) => (family ? [family.parent, ...family.active].map((t) => t.id) : [key])));

describe("the server's answers", () => {
  it("offer a deploy once for each project", () => {
    for (const [name, page] of Object.entries(answers.deploys)) {
      expect(errorsOf("RepoResponse", page), name).toEqual([]);
      const waits = page.waiting.some(({ kind }) => kind === "deploy");
      expect(page.deploy?.item === null, name).toBe(waits);
    }
    expect(answers.deploys.harbor!.deploy).toMatchObject({ label: "Restart", item: { actions: ["deploy"] }, last: { ok: false } });
  });

  it("fit the contract", () => {
    for (const page of [answers.home, answers.snoozed.home]) expect(errorsOf("HomeResponse", page)).toEqual([]);
    for (const [name, page] of repos) expect(errorsOf("RepoResponse", page), name).toEqual([]);
    for (const [name, pages] of Object.entries(answers.archive)) {
      for (const page of pages) expect(errorsOf("ArchivePage", page), name).toEqual([]);
    }
    for (const [name, page] of Object.entries(answers.latest)) expect(errorsOf("LatestResponse", page), name).toEqual([]);
    for (const [id, page] of Object.entries(answers.families)) expect(errorsOf("FamilyPage", page), id).toEqual([]);
    const invented = [answers.with_actions, answers.with_waits.threads, answers.with_items.threads].flatMap((pages) => Object.values(pages));
    for (const page of [...answers.threads, answers.after_sending, answers.snoozed.thread, ...invented]) {
      expect(errorsOf("ThreadResponse", page), page.thread.title).toEqual([]);
      for (const event of page.events.filter(isKnownEvent)) {
        expect(errorsOf("KnownEvent", event), `${page.thread.title}: ${event.kind} ${event.id}`).toEqual([]);
      }
      expect(() => foldThread(page.events), page.thread.title).not.toThrow();
    }
    for (const error of answers.errors) expect(errorsOf("ErrorResponse", error)).toEqual([]);
    for (const sent of answers.sent) expect(errorsOf("thread_id" in sent ? "StartResponse" : "SentResponse", sent)).toEqual([]);
    expect(answers.sent.map((sent) => sent.state)).toEqual(["sent", "held", "sent", "sent"]);
    expect(answers.sent[1]!.question?.choices).toEqual(["secret", "not_secret"]);
    for (const [name, page] of Object.entries(answers.live)) expect(errorsOf("LivePageResponse", page), name).toEqual([]);
    for (const row of answers.live_rows) expect(errorsOf("LiveRowResponse", row), row.row.title).toEqual([]);
    for (const started of answers.started) expect(errorsOf("StartResponse", started)).toEqual([]);
    expect(answers.started.map((started) => started.state)).toEqual(["sent", "held"]);
    expect(errorsOf("CodeResponse", answers.offer)).toEqual([]);
    expect(errorsOf("DevicesResponse", answers.devices)).toEqual([]);
    expect(answers.devices.devices.filter((device) => device.this)).toHaveLength(1);
    expect(answers.devices.devices.filter((device) => device.push)).toHaveLength(1);
    expect(errorsOf("BotSettings", answers.settings)).toEqual([]);
    expect(errorsOf("ProjectFolders", answers.folders)).toEqual([]);
    for (const page of answers.accounts) expect(errorsOf("AccountsResponse", page)).toEqual([]);
    expect(answers.accounts.map(({ sign_in }) => sign_in?.step ?? null)).toEqual([null, "code"]);
    expect(errorsOf("PushKeyResponse", answers.push.key)).toEqual([]);
    expect(errorsOf("PushResponse", answers.push.on)).toEqual([]);
    expect(errorsOf("PushOffResponse", answers.push.off)).toEqual([]);
    for (const test of answers.push.tests) expect(errorsOf("PushTestResponse", test)).toEqual([]);
    expect(answers.push.tests.map(({ outcome, status }) => [outcome, status])).toEqual([["taken", 201], ["refused", 403]]);
  });

  it("say on the project's page what its Live page holds", () => {
    for (const [name, { cards, problems }] of Object.entries(answers.live)) {
      const holds = cards.length + problems.length > 0 ? { cards: cards.length, problems: problems.length } : null;
      expect(answers.repos[name]?.live_page, name).toEqual(holds);
    }
  });

  it("know a message that was sent from here by the id it got here", () => {
    const said = foldThread(answers.after_sending.events).filter((item) => item.type === "said");
    expect(said.at(-1)).toMatchObject({ actor: "owner", clientId: "message-0000000000" });
  });

  it("say what can be done with a session, and with which run", () => {
    const actions = Object.fromEntries(Object.entries(answers.with_actions).map(([name, page]) => [name, page.actions]));
    const later = { until: null, when_short: false };
    const branch = (id: string, busy = false) => ({ instance_id: id, name: `claude-bot/${id}`, into: "master", busy });
    const none = { stop: null, branch: null, later, open: [], started: [] };
    // Any finished answer can be marked as missed, once, also while something else works.
    const finished: Record<string, Record<string, null>> = {
      act_held: { "t-90": null }, act_failed: { "t-91": null }, act_resolving: { "t-92": null }, act_paused: { "t-93": null },
      act_busy: { "t-94": null, "q-94": null }, act_gone: { "t-95": null }, act_parked: {},
    };
    expect(actions).toEqual(
      Object.fromEntries(
        Object.entries({
          act_held: { ...none, branch: branch("t-90"), can: { branch: "t-90", close: "q-90", where: "t-90" } },
          act_failed: { ...none, branch: branch("t-91"), can: { branch: "t-91", resolve: "t-91", close: "t-91", where: "t-91" } },
          act_resolving: { ...none, stop: "q-92", later: null, can: { branch: "t-92" } },
          act_paused: { ...none, can: { branch: "t-93", continue: "t-93", close: "t-93", where: "t-93" } },
          act_busy: { ...none, branch: { ...branch("q-94", true), name: "claude-bot/t-94" }, can: { branch: "t-94" } },
          act_gone: { ...none, can: { branch: "t-95", close: "t-95", where: "t-95" } },
          act_parked: { ...none, later: null, can: { start_now: "q-96", stop_waiting: "q-96" } },
        }).map(([name, can]) => [name, { ...can, answers: actions[name]!.answers, missed: finished[name]! }]),
      ),
    );
    // A new session can go on from an answer, and only from one that is there.
    for (const [name, { events }] of Object.entries(answers.with_actions)) {
      const messages = new Set(events.map((event) => event.message_id));
      for (const message of Object.keys(actions[name]!.answers)) expect(messages, name).toContain(message);
    }
  });

  it("say what can be done about what is no session, and show it first", () => {
    const { home } = answers.with_items;
    expect(errorsOf("HomeResponse", home)).toEqual([]);
    const items = new Map(home.waiting.map((item) => [item.kind, item]));
    expect(items.get("secret_request")).toMatchObject({ actions: ["allow", "deny"], stamp: null });
    expect(items.get("update_ready")).toMatchObject({ actions: ["apply", "later"], stamp: null });
    expect(items.get("peer_run_once")).toMatchObject({ actions: ["run", "decline"], stamp: null });
    // What is approved or run is the command that was shown.
    const deploys = home.waiting.filter((item) => item.kind === "deploy");
    expect(deploys.length).toBeGreaterThan(0);
    for (const { key, actions, about, stamp } of deploys) {
      expect(actions, key).toHaveLength(1);
      expect(stamp, key).toBeTruthy();
      expect(about.map(({ what }) => what), key).toContain("command");
    }
    expect(answers.outcomes.map(({ ok }) => ok)).toContain(true);
  });

  it("know a session that was put off by its state, and list it only there", () => {
    const { home, thread } = answers.snoozed;
    expect(home.snoozed.length).toBeGreaterThan(1);
    expect(thread.thread.state).toBe("snoozed");
    const item = home.snoozed.find(({ thread_id }) => thread_id === thread.thread.id);
    expect(thread.actions.later).toEqual({ until: item?.until, when_short: item?.when_short });
    expect(home.snoozed.map(({ when_short }) => when_short)).toContain(true);
    expect(errorsOf("PutOffResponse", answers.sent_later)).toEqual([]);
    expect(answers.sent_later.stayed.length).toBeGreaterThan(0);
    const off = new Set(home.snoozed.map(({ thread_id }) => thread_id));
    for (const other of [...home.waiting, ...home.running]) expect(off).not.toContain(other.thread_id);
    const members = home.families.flatMap((family) => [family.parent, ...family.active]);
    for (const member of members) expect(member.state === "snoozed", member.title).toBe(off.has(member.id));
    for (const { active, counts } of home.families) {
      expect(counts.snoozed).toBe(active.filter(({ state }) => state === "snoozed").length);
    }
    const shown = activeIds(entriesOf(groupSessions(home)));
    for (const { thread_id: id, title } of home.snoozed) {
      if (!members.some((member) => member.id === id)) expect(shown, title).not.toContain(id);
    }
  });

  it("count the inbox as it is drawn here", () => {
    const homes = {
      home: answers.home, snoozed: answers.snoozed.home, with_waits: answers.with_waits.home, with_items: answers.with_items.home,
    };
    for (const [name, home] of Object.entries(homes)) {
      expect(home.inbox, name).toBe(groupSessions(home).inbox.length);
    }
    expect(homes.with_items.inbox).toBeGreaterThan(homes.snoozed.inbox);
  });

  it("name what stands in the inbox as it is drawn here, with the notices", () => {
    const { home, snoozed, with_waits, with_items } = answers;
    for (const page of [home, snoozed.home, with_waits.home, with_items.home]) {
      expect([...page.inbox_places].sort()).toEqual([...new Set(placesOf(groupSessions(page)))].sort());
    }
    expect(with_items.home.inbox_places.filter((id) => id.startsWith("deploy:")).length).toBeGreaterThan(1);
  });

  it("have something of everything, so the rest of this file is about something", () => {
    const { inbox, working, resting } = groupSessions(answers.with_waits.home);
    for (const group of [inbox, working, resting]) expect(group.length).toBeGreaterThan(0);
    expect(answers.home.families.length).toBeGreaterThan(0);
    expect(Object.values(answers.archive).flat().length).toBeGreaterThan(0);
    const states = answers.threads.map((page) => page.thread.state);
    expect(states).toContain("unknown");
  });

  it("agree about what waits by itself, what is late and what asked too long ago", () => {
    const { home, repo, threads } = answers.with_waits;
    for (const page of [home, repo]) {
      const groups = groupSessions(page, "threads" in page ? page.threads : []);
      const inbox = activeIds(groups.inbox);
      const resting = activeIds(groups.resting);
      const id = (name: string) => threads[name]!.thread.id;
      for (const name of ["wait_wake", "wait_watch", "wait_usage", "wait_brake", "wait_others"]) {
        expect(threads[name]!.thread.state, name).toBe("resting");
        expect(resting, name).toContain(id(name));
        expect(inbox, name).not.toContain(id(name));
      }
      // A wait that is late, and one that ends with something the owner has to do.
      for (const name of ["wait_late", "wait_owner", "wait_pick"]) expect(inbox, name).toContain(id(name));
      // It keeps its mark, in the archive.
      for (const name of ["wait_old_question", "wait_old_failure", "wait_old_pick"]) {
        expect(["waiting", "failed"], name).toContain(threads[name]!.thread.state);
        expect([...inbox, ...resting], name).not.toContain(id(name));
        expect(page.waiting.some((item) => item.thread_id === id(name)), name).toBe(false);
        expect(repo.archive.entries.some((entry) => entry.thread.id === id(name)), name).toBe(true);
      }
    }
  });

  const active: [string, ActiveSessions][] = [
    ["home", answers.home], ["snoozed", answers.snoozed.home], ...repos,
    ["home with waits", answers.with_waits.home], ["project with waits", answers.with_waits.repo],
  ];
  it.each(active)("%s only brings families that are active", (_, page) => {
    for (const family of page.families) expect(isFamilyActive(family, page), family.parent.title).toBe(true);
  });

  it.each(active)("%s says the same about a session as its waiting list does", (_, page) => {
    const now = page.generated_at;
    const group = (kind: "needs_you" | "your_turn") => page.waiting.filter((w) => waitingGroup(w, now) === kind);
    const asks = new Set(group("needs_you").filter((w) => w.kind !== "failed_run").map((w) => w.thread_id));
    const turns = new Set(group("your_turn").map((w) => w.thread_id));
    const threads = page.families.flatMap((family) => [family.parent, ...family.active]);
    for (const thread of threads.filter((t) => t.state === "waiting")) expect(asks, thread.title).toContain(thread.id);
    for (const thread of threads.filter((t) => t.state === "your_turn")) expect(turns, thread.title).toContain(thread.id);
    // The server only sends what still asks, and only a session is a thread.
    for (const item of page.waiting) {
      if (item.thread_id === null) expect(waitingGroup(item, now), item.key).toBe("notice");
      else expect(["needs_you", "your_turn"], item.key).toContain(waitingGroup(item, now));
    }
    const live = new Set(page.running.map((session) => session.thread_id));
    for (const item of page.waiting) if (item.thread_id !== null) expect(live).not.toContain(item.thread_id);
  });

  it.each(repos)("%s has every session once: active or in the archive", (name, page) => {
    const listed = [...page.archive.entries, ...(answers.archive[name] ?? []).flatMap((older) => older.entries)];
    const ids = listed.map((entry) => entry.thread.id);
    expect(ids.length).toBe(new Set(ids).size);
    // The other pages are only in the file for some projects.
    if (page.archive.cursor === null || answers.archive[name]) expect(ids.length).toBe(page.archive.count);
    const shown = activeIds(entriesOf(groupSessions(page, page.threads)));
    for (const { thread, family } of listed) {
      expect(shown, thread.title).not.toContain(thread.id);
      if (family) expect(isFamilyActive(family, page), thread.title).toBe(false);
    }
  });

  it("list the members of a family once, and only those that are done", () => {
    for (const page of Object.values(answers.families)) {
      const ids = page.members.map((member) => member.id);
      expect(new Set(ids).size).toBe(ids.length);
      for (const member of page.members) expect(["running", "queued", "waiting", "resting"]).not.toContain(member.state);
    }
  });

  it("give what was said before the log, and nothing that is in it", () => {
    const { thread, started, pages } = answers.with_older;
    for (const page of pages) expect(errorsOf("OlderResponse", page)).toEqual([]);
    expect(thread.events).toEqual([]);
    const [last, first, before] = pages;
    expect(last!.cursor).not.toBeNull();
    expect(first!.cursor).toBeNull();
    const at = [...first!.messages, ...last!.messages].map((message) => message.at);
    expect(at).toEqual([...at].sort((a, b) => a - b));
    const known = new Set(started.events.map((event) => event.message_id));
    expect(before!.messages.length).toBeGreaterThan(0);
    for (const { id, at: sent } of before!.messages) {
      expect(known).not.toContain(id);
      expect(sent).toBeLessThan(started.events[0]!.ts);
    }
  });

  it("give the page around a place, and say that it is that one", () => {
    const { around, older_around: older, started } = answers.with_older;
    expect(errorsOf("ThreadResponse", around)).toEqual([]);
    expect(errorsOf("OlderResponse", older)).toEqual([]);
    expect(around.events.map((event) => event.id)).toContain(around.around);
    expect(around.later).toEqual([]);
    expect(started.later).toBeUndefined();
    expect(older.messages.map((message) => message.id)).toContain(older.around);
    expect(older.after).not.toBeUndefined();
  });

  it("find sessions, projects and what was said, with the words marked", () => {
    const { names, project, short, nothing, many, session, reading } = answers.search;
    for (const page of Object.values(answers.search)) expect(errorsOf("SearchResponse", page)).toEqual([]);
    expect(names.sessions).toHaveLength(1);
    expect(project.projects).toEqual(["almanac"]);
    expect(short.state.names_only).toBe(true);
    expect([nothing.found, nothing.sessions, nothing.cursor]).toEqual([[], [], null]);
    expect(reading.state.reading).toBe(40);
    expect(many.found.map((found) => [found.hits.length, found.more])).toEqual([[3, true]]);
    expect(session.found[0]!.hits.length).toBeGreaterThan(3);
    expect(session.cursor).not.toBeNull();
    const hits = names.found.flatMap((found) => found.hits);
    expect(new Set(hits.map((hit) => /^(old-)?\d+$/.exec(hit.place)?.[1] ?? "log"))).toEqual(new Set(["log", "old-"]));
    for (const { line } of hits) expect(line.filter((part) => part.marked).map((part) => part.text.toLowerCase())).toContain("moon");
  });

  it("have room for every voice message the app sends, and give up on it before the app does", () => {
    const { bytes, clips, kinds, upload_secs, hear_secs } = answers.voice;
    expect(MAX_CLIPS).toBeLessThanOrEqual(clips);
    // Next to the clips there is the text, at up to 4 bytes a character.
    expect(MAX_BYTES + 4 * MAX_CHARS).toBeLessThan(bytes);
    for (const kind of KINDS) expect(kinds).toContain(kind.split(";")[0]);
    // Otherwise the app says that it failed while the bot goes on and starts the turn.
    expect(UPLOAD_TIMEOUT / 1000).toBeGreaterThan(upload_secs + hear_secs + 30);
  });
});
