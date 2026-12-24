import type { SentResponse } from "../../contract";
import { whyNotSent } from "./refused";

/*
 * What this device still has to say. It lives outside the pages, so a message
 * goes on being sent when you look at something else, and in localStorage, so
 * it is still there after the phone threw the page away.
 */

/*
 * `to` is where a text goes: the id of a thread, or the address of an ask
 * screen (`askHref`). There it starts a session, and moves to that thread as
 * soon as the bot says which one it is.
 */

/** Something you wrote that is not in the thread yet. */
export interface Unsent {
  /** What makes a second try the same message. */
  id: string;
  text: string;
  /** Milliseconds, on this device's clock. */
  at: number;
  /** `held`: it may hold a secret, and the bot asks about it in Discord. */
  state: "sending" | "sent" | "failed" | "held";
  /** Why it failed, made to be read. */
  problem: string | null;
}

export interface Outbox {
  /** The same list again as long as nothing changed. */
  of(to: string): readonly Unsent[];
  /**
   * Ends with the thread it is in, or null when the bot said no or nothing.
   * Never rejects: how it went is in `of`.
   */
  send(to: string, text: string): Promise<string | null>;
  /** The same message once more. */
  retry(to: string, id: string): Promise<string | null>;
  remove(to: string, ids: readonly string[]): void;
  /** What is in the text box and was not sent. */
  draft(to: string): string;
  keepDraft(to: string, text: string): void;
  subscribe(listener: () => void): () => void;
}

/** What the server takes, in characters and not in the units of a JS string. */
export const MAX_CHARS = 16_000;

const UNSENT = "own-app:unsent:";
const DRAFT = "own-app:draft:";
/** By then its event would have come. A bot that keeps no log never sends one. */
const SENT_FOR = 10 * 60_000;

/** No `randomUUID`: a browser only has that on https, and this page is plain http. */
export const newId = (): string =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");

/** localStorage, or this page's own memory in a browser that keeps nothing or is full. */
function createStorage() {
  const memory = new Map<string, string | null>();
  return {
    read(key: string): string | null {
      const here = memory.get(key);
      if (here !== undefined) return here;
      try {
        return localStorage.getItem(key);
      } catch {
        return null;
      }
    },
    write(key: string, value: string | null) {
      try {
        if (value === null) localStorage.removeItem(key);
        else localStorage.setItem(key, value);
        memory.delete(key);
      } catch {
        memory.set(key, value);
      }
    },
  };
}

const STATES = new Set<unknown>(["sending", "sent", "failed", "held"]);
const isUnsent = (value: unknown): value is Unsent => {
  if (typeof value !== "object" || value === null) return false;
  const { id, text, at, state } = value as Partial<Record<keyof Unsent, unknown>>;
  return typeof id === "string" && typeof text === "string" && typeof at === "number" && STATES.has(state);
};

function parse(raw: string | null): Unsent[] {
  try {
    const list: unknown = JSON.parse(raw ?? "[]");
    return Array.isArray(list) ? list.filter(isUnsent) : [];
  } catch {
    return [];
  }
}

/** `say` gives the thread when that is not where it was sent to. */
export function createOutbox(
  say: (to: string, id: string, text: string) => Promise<SentResponse & { thread_id?: string }>,
): Outbox {
  const storage = createStorage();
  const listeners = new Set<() => void>();
  /** What `of` gave, until something changes. */
  const shown = new Map<string, readonly Unsent[]>();
  /** Messages this page is waiting for an answer about. */
  const inFlight = new Set<string>();

  const tell = () => {
    for (const listener of listeners) listener();
  };
  // From storage every time: another tab can have changed it.
  const load = (to: string) =>
    parse(storage.read(UNSENT + to)).filter((m) => m.state !== "sent" || Date.now() - m.at < SENT_FOR);
  const change = (to: string, next: (list: Unsent[]) => Unsent[]) => {
    const list = next(load(to));
    storage.write(UNSENT + to, list.length > 0 ? JSON.stringify(list) : null);
    shown.delete(to);
    tell();
  };
  window.addEventListener("storage", ({ key }) => {
    if (key !== null && !key.startsWith(UNSENT)) return;
    shown.clear();
    tell();
  });

  async function deliver(to: string, message: Unsent): Promise<string | null> {
    const { id, text } = message;
    /** Not when it is gone by now: its event came before the answer did. */
    const become = (how: Pick<Unsent, "state" | "problem">) =>
      change(to, (list) => list.map((m) => (m.id === id ? { ...m, ...how } : m)));
    inFlight.add(id);
    become({ state: "sending", problem: null });
    try {
      const { state, thread_id: thread = to } = await say(to, id, text);
      inFlight.delete(id);
      if (thread === to) become({ state, problem: null });
      else {
        // First there and then gone here, so it is never in neither.
        change(thread, (list) => [...list.filter((m) => m.id !== id), { ...message, state, problem: null }]);
        change(to, (list) => list.filter((m) => m.id !== id));
      }
      return thread;
    } catch (error) {
      inFlight.delete(id);
      become({ state: "failed", problem: whyNotSent(error) });
      return null;
    }
  }

  return {
    of(to) {
      let list = shown.get(to);
      if (!list) {
        // Nobody is waiting for the answer any more: the page went away meanwhile.
        list = load(to).map((m) =>
          m.state === "sending" && !inFlight.has(m.id) ? { ...m, state: "failed", problem: whyNotSent(null) } : m,
        );
        shown.set(to, list);
      }
      return list;
    },
    async send(to, text) {
      const message: Unsent = { id: newId(), text, at: Date.now(), state: "sending", problem: null };
      inFlight.add(message.id);
      change(to, (list) => [...list, message]);
      return deliver(to, message);
    },
    async retry(to, id) {
      const message = load(to).find((m) => m.id === id);
      return message && !inFlight.has(id) ? deliver(to, message) : null;
    },
    remove(to, ids) {
      if (load(to).some((m) => ids.includes(m.id))) {
        change(to, (list) => list.filter((m) => !ids.includes(m.id)));
      }
    },
    draft: (to) => storage.read(DRAFT + to) ?? "",
    keepDraft: (to, text) => storage.write(DRAFT + to, text === "" ? null : text),
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
