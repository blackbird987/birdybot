import type { FoundSession, FoundText, OlderMessage, SearchHit, SearchRequest, SearchResponse, ThreadResponse } from "../contract";
import { folded, placesOf, wordsIn } from "../src/lib/words";
import { summaries } from "./home";
import { allOlder } from "./older";

/** As the bot does it (bot/app_server/search.py), only without an index. */
const PAGE = 20;
const PER_SESSION = 3;
const ROOM = 60;

function lineOf(text: string, words: readonly string[]): FoundText[] {
  const visible = text.replace(/[*`#]/g, "").replace(/\s+/g, " ").trim();
  const [first] = placesOf(visible, words);
  if (!first) return [{ text: visible.slice(0, 3 * ROOM) }];
  const from = Math.max(0, first[0] - ROOM);
  const cut = visible.slice(from, from + 3 * ROOM);
  const line: FoundText[] = [];
  let at = 0;
  for (const [start, end] of placesOf(cut, words)) {
    if (start > at) line.push({ text: cut.slice(at, start) });
    line.push({ text: cut.slice(start, end), marked: true });
    at = end;
  }
  if (at < cut.length) line.push({ text: cut.slice(at) });
  if (from > 0) line.unshift({ text: "\u2026" });
  if (from + cut.length < visible.length) line.push({ text: "\u2026" });
  return line;
}

const WHO: Record<string, SearchHit["from"]> = { owner: "owner", guest: "guest", session: "session" };

interface Said extends Omit<SearchHit, "line"> {
  text: string;
}

function said(thread: ThreadResponse | undefined, older: readonly OlderMessage[]): Said[] {
  const old = older.map(({ id, at, from, text }) => ({ place: `old-${id}`, at, from, text }));
  const log = (thread?.events ?? [])
    .filter(({ kind, data }) => (kind === "inbound" && !(data as { prompt?: boolean }).prompt) || kind === "result" || kind === "message")
    .map(({ id, ts, actor, body }) => ({ place: String(id), at: ts, from: WHO[actor] ?? ("bot" as const), text: body }));
  return [...old, ...log].reverse();
}

export function searchIn(threads: readonly ThreadResponse[], { words: typed, project, mine, thread }: SearchRequest): SearchResponse {
  const words = wordsIn(typed);
  const holds = (text: string) => {
    const { text: plain } = folded(text);
    return words.length > 0 && words.every((word) => plain.includes(word));
  };
  const short = words.every((word) => word.length < 3);
  const all = summaries.filter(({ id, repo }) => (thread === undefined || id === thread) && (project === undefined || repo === project));
  const found: FoundSession[] = all.flatMap((summary) => {
    if (short) return [];
    const hits = said(threads.find((t) => t.thread.id === summary.id), allOlder(summary.id))
      .filter(({ from, text }) => (!mine || from === "owner") && holds(text))
      .map(({ text, ...hit }) => ({ ...hit, line: lineOf(text, words) }));
    const shown = thread === undefined ? hits.slice(0, PER_SESSION) : hits;
    return hits.length === 0
      ? []
      : [{ thread: summary.id, title: summary.title, repo: summary.repo ?? "", state: summary.state, hits: shown, more: hits.length > shown.length }];
  });
  found.sort((a, b) => b.hits[0]!.at - a.hits[0]!.at);
  const names = !mine && thread === undefined;
  return {
    sessions: names ? all.filter(({ title }) => holds(title)).sort((a, b) => b.last_activity_at - a.last_activity_at).slice(0, PAGE) : [],
    more_sessions: false,
    projects: names && project === undefined ? [...new Set(all.flatMap(({ repo }) => repo ?? []))].filter(holds) : [],
    found,
    cursor: null,
    state: { names_only: short, reading: null, older: "whole", log: true, stopped: false, trouble: false },
  };
}
