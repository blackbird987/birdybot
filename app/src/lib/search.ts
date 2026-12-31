import { useEffect, useState, useSyncExternalStore } from "react";
import type { FoundSession, SearchHit, SearchRequest, SearchResponse, SearchState } from "../../contract";
import { type AppData, useData } from "./data";
import { type PageMemory, type Pages, usePageMemory } from "./pages";
import { AWAY, awayBy } from "./reach";
import { Refused, whyNot } from "./refused";
import type { Place } from "./router";
import { wordsIn } from "./words";

/*
 * The questions of the search page, and what came back. It lives in the page's
 * memory, so who comes back from a session finds the same list, without a question.
 * The words are in no address and in nothing that is stored.
 */

/** Between the last letter and the question. */
export const PAUSE = 200;
/** Between two looks at how far the bot is with reading everything. */
export const LOOK = 3000;
/** Another tab of this device asked something newer. Its question ends, and then ours can be asked. */
const AGAIN = 500;
const TRIES = 4;

const HAS_NONE = "This bot can\u2019t search yet. It can after its next update.";

export interface Choice {
  mine: boolean;
  project: string | null;
}

/** What was found with some words, all pages of it together. */
export interface Answer extends Choice {
  /** Another one for every question, and the same one with more pages. */
  id: number;
  typed: string;
  /** The words as they are looked for, for the marks. */
  words: string[];
  sessions: SearchResponse["sessions"];
  more_sessions: boolean;
  projects: string[];
  found: FoundSession[];
  cursor: string | null;
  state: SearchState;
}

export type Asked = "words" | "more" | { thread: string };

export interface SearchView extends Choice {
  typed: string;
  answer: Answer | null;
  /** What is being asked now: with new words, the next page, or more of the session with this id. */
  asking: Asked | null;
  /** Why the last question got no answer, and which one that was. */
  problem: string | null;
  failed: Asked | null;
  /** How the search is doing, by the newest answer of any kind. */
  state: SearchState | null;
}

/** Each hit once, the newest first. */
function together(had: readonly SearchHit[], more: readonly SearchHit[]): SearchHit[] {
  const known = new Set(had.map(({ place }) => place));
  return [...had, ...more.filter(({ place }) => !known.has(place))].sort((a, b) => b.at - a.at);
}

/** A session stays where it is, also when the next page has more of it. */
export function joinFound(had: readonly FoundSession[], more: readonly FoundSession[]): FoundSession[] {
  const found = new Map(had.map((session) => [session.thread, session]));
  for (const next of more) {
    const before = found.get(next.thread);
    found.set(next.thread, before ? { ...before, hits: together(before.hits, next.hits), more: before.more || next.more } : next);
  }
  return [...found.values()];
}

/** Of a hit, as the address of a session has it. */
export const placeOf = (hit: string): Place => (hit.startsWith("old-") ? hit.slice(4) : Number(hit));

function whyNoAnswer(error: unknown): string {
  if (error instanceof Refused && (error.status === 404 || error.status === 405)) return HAS_NONE;
  const away = awayBy(error);
  return away ? AWAY[away] : whyNot(error);
}

const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));

export class Search {
  private now: SearchView;
  private readonly listeners = new Set<() => void>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  /** Only what came back on the last question counts. */
  private asked = 0;
  /** Where to go on inside a session. */
  private inside = new Map<string, string>();
  /** The field takes the keyboard the first time, and not when you come back. */
  isNew = true;

  constructor(private readonly ask: AppData["search"], project: string | null) {
    this.now = { typed: "", mine: false, project, answer: null, asking: null, problem: null, failed: null, state: null };
  }

  readonly view = (): SearchView => this.now;
  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  private set(change: Partial<SearchView>): void {
    this.now = { ...this.now, ...change };
    this.listeners.forEach((listener) => listener());
  }

  type(typed: string): void {
    this.set({ typed });
    clearTimeout(this.timer);
    if (typed.trim() === "") this.empty();
    else this.timer = setTimeout(() => this.go(), PAUSE);
  }

  /** Asks what is in the field, when that is not what the list is about already. */
  go(again = false): void {
    clearTimeout(this.timer);
    const { typed, mine, project, answer, asking, problem } = this.now;
    const words = typed.trim();
    if (words === "") return;
    if (!again && answer && asking !== "words" && !problem && answer.typed === words && answer.mine === mine && answer.project === project) return;
    void this.put("words", { words, ...(mine && { mine }), ...(project !== null && { project }) }, (response, id) => {
      const { state, ...found } = response;
      this.inside.clear();
      return { ...found, id, typed: words, words: wordsIn(words), mine, project, state };
    });
  }

  choose(choice: Partial<Choice>): void {
    const { mine, project } = this.now;
    if ((choice.mine ?? mine) === mine && (choice.project === undefined ? project : choice.project) === project) return;
    this.set(choice);
    this.go();
  }

  /** The next page. */
  more(): void {
    const { answer, asking } = this.now;
    if (!answer?.cursor || asking) return;
    void this.put("more", { ...this.request(answer), cursor: answer.cursor }, ({ found, cursor, state }) => ({
      ...answer, found: joinFound(answer.found, found), cursor, state,
    }));
  }

  /** More of one session, under what is there of it. */
  moreIn(thread: string): void {
    const { answer, asking } = this.now;
    if (!answer || asking) return;
    const from = this.inside.get(thread);
    void this.put({ thread }, { ...this.request(answer), thread, ...(from && { cursor: from }) }, ({ found, cursor }) => {
      if (cursor) this.inside.set(thread, cursor);
      const joined = joinFound(answer.found, found.filter((session) => session.thread === thread));
      return { ...answer, found: joined.map((session) => (session.thread === thread ? { ...session, more: cursor !== null } : session)) };
    });
  }

  /** How far the bot is, and it goes on with what is new. */
  look(): void {
    if (this.now.asking || document.visibilityState === "hidden") return;
    const asked = this.asked;
    this.ask({ words: "" }).then(
      ({ state }) => {
        if (asked === this.asked) this.set({ state });
      },
      // It is only a look: without words there is nothing to say no to.
      (error: unknown) => {
        if (asked === this.asked && whyNoAnswer(error) === HAS_NONE) this.set({ problem: HAS_NONE, failed: "words" });
      },
    );
  }

  /** The page is on the screen. What was left on its way when it went is asked for again. */
  start(): void {
    const { typed, answer, asking } = this.now;
    if (typed.trim() === "") this.look();
    else if (!answer && !asking) this.go();
  }

  private empty(): void {
    this.asked += 1;
    this.set({ answer: null, asking: null, problem: null, failed: null });
  }

  private request({ typed, mine, project }: Answer): SearchRequest {
    return { words: typed, ...(mine && { mine }), ...(project !== null && { project }) };
  }

  private async put(
    asking: Asked, request: SearchRequest, take: (response: SearchResponse, id: number) => Answer,
  ): Promise<void> {
    const id = ++this.asked;
    this.set({ asking, problem: null, failed: null });
    for (let left = TRIES; ; ) {
      try {
        const response = await this.ask(request);
        if (id !== this.asked) return;
        this.set({ answer: take(response, id), asking: null, state: { ...response.state } });
        return;
      } catch (error) {
        if (id !== this.asked) return;
        left -= 1;
        if (error instanceof Refused && error.code === "stale" && left > 0) {
          await wait(AGAIN);
          if (id !== this.asked) return;
          continue;
        }
        // What is there is about other words, and would look like the answer to these.
        this.set({ asking: null, problem: whyNoAnswer(error), failed: asking, ...(asking === "words" && { answer: null }) });
        return;
      }
    }
  }
}

const KEPT = "search";

/** The search of this page. */
export function useSearch(project: string | null): { search: Search; view: SearchView } {
  const data = useData();
  const { kept } = usePageMemory();
  const [search] = useState(() => {
    const had = kept.get(KEPT) as Search | undefined;
    const now = had ?? new Search((request) => data.search(request), project);
    kept.set(KEPT, now);
    return now;
  });
  const view = useSyncExternalStore(search.subscribe, search.view);
  useEffect(() => search.start(), [search]);
  useEffect(() => search.choose({ project }), [search, project]);
  const reading = view.state !== null && view.state.reading !== null;
  useEffect(() => {
    if (!reading) return;
    const timer = setInterval(() => search.look(), LOOK);
    return () => clearInterval(timer);
  }, [search, reading]);
  return { search, view };
}

export interface Opened {
  id: string;
  title: string;
  repo: string;
}

const LAST = 6;

function openedIn({ answers, heading }: PageMemory, id: string): Opened | null {
  for (const answer of answers.values()) {
    const thread = (answer as { thread?: { id: string; title: string; repo: string | null } } | null)?.thread;
    if (thread?.id === id) return { id, title: thread.title, repo: thread.repo ?? "" };
  }
  return heading && { id, title: heading.title, repo: heading.repo };
}

/** The sessions you opened, the last one first. */
export function openedLast(pages: Pages): Opened[] {
  const opened = new Map<string, Opened>();
  for (const [address, page] of [...pages].reverse()) {
    const id = /^#\/thread\/(\d+)/.exec(address)?.[1];
    const session = id && !opened.has(id) ? openedIn(page, id) : null;
    if (session) opened.set(session.id, session);
  }
  return [...opened.values()].slice(0, LAST);
}
