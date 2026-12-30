import type { HomeResponse } from "../../contract";
import { groupSessions } from "./sessions";

export interface Next {
  id: string;
  title: string;
}

/** After this long the bot's answer says it better than what was done from here. */
const KNOWN_AFTER = 60;

/**
 * The first in the inbox that was not just dealt with. `home` is what this
 * device has already, so on the page of a session it can be from before.
 * `done`: the sessions something was sent to, closed or put off, and when, in
 * the bot's own seconds. `shown`: what is on the screen, and stays there when it
 * still waits.
 */
export function nextUp(home: HomeResponse, done: ReadonlyMap<string, number>, shown: Next | null = null): Next | null {
  const isDone = (id: string, since: number | null) => {
    const at = done.get(id);
    return at !== undefined && home.generated_at - at < KNOWN_AFTER && (since === null || since <= at);
  };
  const all = groupSessions(home).inbox.flatMap(({ waiting }): Next[] => {
    const item = waiting.find(({ thread_id: id, since }) => id !== null && !isDone(id, since));
    return item?.thread_id ? [{ id: item.thread_id, title: item.title || "Untitled session" }] : [];
  });
  return all.find(({ id }) => id === shown?.id) ?? all[0] ?? null;
}
