import type { SentResponse } from "../../contract";
import { whyNotSent } from "./refused";

/*
 * What this device still has to say. It lives outside the pages, so a message
 * goes on being sent when you look at something else, and in localStorage, so
 * it is still there after the phone threw the page away.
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
  of(threadId: string): readonly Unsent[];
  /** Ends when the bot answered, or did not. Never rejects: how it went is in `of`. */
  send(threadId: string, text: string): Promise<void>;
  /** The same message once more. */
  retry(threadId: string, id: string): Promise<void>;
  remove(threadId: string, ids: readonly string[]): void;
  /** What is in the text box and was not sent. */
  draft(threadId: string): string;
  keepDraft(threadId: string, text: string): void;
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

export function createOutbox(say: (threadId: string, id: string, text: string) => Promise<SentResponse>): Outbox {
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
  const load = (threadId: string) =>
    parse(storage.read(UNSENT + threadId)).filter((m) => m.state !== "sent" || Date.now() - m.at < SENT_FOR);
  const change = (threadId: string, next: (list: Unsent[]) => Unsent[]) => {
    const list = next(load(threadId));
    storage.write(UNSENT + threadId, list.length > 0 ? JSON.stringify(list) : null);
    shown.delete(threadId);
    tell();
  };
  window.addEventListener("storage", ({ key }) => {
    if (key !== null && !key.startsWith(UNSENT)) return;
    shown.clear();
    tell();
  });

  async function deliver(threadId: string, message: Unsent) {
    const { id, text } = message;
    /** Not when it is gone by now: its event came before the answer did. */
    const become = (how: Pick<Unsent, "state" | "problem">) =>
      change(threadId, (list) => list.map((m) => (m.id === id ? { ...m, ...how } : m)));
    inFlight.add(id);
    become({ state: "sending", problem: null });
    try {
      const { state } = await say(threadId, id, text);
      inFlight.delete(id);
      become({ state, problem: null });
    } catch (error) {
      inFlight.delete(id);
      become({ state: "failed", problem: whyNotSent(error) });
    }
  }

  return {
    of(threadId) {
      let list = shown.get(threadId);
      if (!list) {
        // Nobody is waiting for the answer any more: the page went away meanwhile.
        list = load(threadId).map((m) =>
          m.state === "sending" && !inFlight.has(m.id) ? { ...m, state: "failed", problem: whyNotSent(null) } : m,
        );
        shown.set(threadId, list);
      }
      return list;
    },
    async send(threadId, text) {
      const message: Unsent = { id: newId(), text, at: Date.now(), state: "sending", problem: null };
      inFlight.add(message.id);
      change(threadId, (list) => [...list, message]);
      await deliver(threadId, message);
    },
    async retry(threadId, id) {
      const message = load(threadId).find((m) => m.id === id);
      if (message && !inFlight.has(id)) await deliver(threadId, message);
    },
    remove(threadId, ids) {
      if (load(threadId).some((m) => ids.includes(m.id))) {
        change(threadId, (list) => list.filter((m) => !ids.includes(m.id)));
      }
    },
    draft: (threadId) => storage.read(DRAFT + threadId) ?? "",
    keepDraft: (threadId, text) => storage.write(DRAFT + threadId, text === "" ? null : text),
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
