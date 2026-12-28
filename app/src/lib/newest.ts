import type { LiveSession } from "../../contract";
import type { Turn, ViewItem } from "./fold";
import { asksOwner } from "./turns";

/** What is worth coming back for: an answer, or something that waits on the owner. */
export const newsOf = (items: readonly ViewItem[]): ViewItem[] =>
  items.filter((item) => item.type === "answer" || asksOwner(item));

/** Zero when there is none. An edit keeps the id, so what only changed is not newer. */
export const newestId = (news: readonly ViewItem[]): number => news.reduce((id, item) => Math.max(id, item.id), 0);

/** The place of what is going on now, next to the keys of the items. */
export const LIVE = "live";

/**
 * Where a session opens: at what waits on the owner, else at the start of the
 * last answer, else at what goes on now. A last turn with none of these opens
 * at what was asked. Null is the top of the page.
 */
export function landingOf(turns: readonly Turn[], live: LiveSession | null): string | null {
  const last = turns.at(-1);
  const news = newsOf(last?.items ?? []);
  const item = news.findLast(asksOwner) ?? news.at(-1);
  if (item) return item.key;
  if (live) return LIVE;
  return last && turns.length > 1 ? last.key : null;
}
