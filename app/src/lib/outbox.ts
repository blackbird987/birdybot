import type { ChosenSettings, SentResponse } from "../../contract";
import { type Clip, createClipStore } from "./clips";
import { COUNTS_FOR, type OnItsWay } from "./overlay";
import { UNKNOWN, Unsendable, whyNotSent } from "./refused";

/*
 * What this device still has to say. It lives outside the pages, so a message
 * goes on being sent when you look at something else, and in localStorage, so
 * it is still there after the phone threw the page away. Of a voice clip only
 * the facts are here, its sound is in clips.ts.
 */

/*
 * `to` is where a text goes: the id of a thread, or the address of a screen
 * that starts a session (`askHref`, `newHref`). From there it moves to the
 * thread as soon as the bot says which one it is.
 */

/** What a message is for, so it can be named where its thread is not at hand. */
export interface About {
  title: string;
  repo: string;
}

/** Something you wrote that is not in the thread yet. */
export interface Unsent extends About {
  /** What makes a second try the same message. */
  id: string;
  /** Empty when it is only voice. */
  text: string;
  /** In the order they go in, after the text. Once it is sent their sound is gone. */
  clips: readonly Clip[];
  /** What the session it starts gets. They belong to the message, so another try asks for the same. */
  settings: ChosenSettings;
  /** Milliseconds, on this device's clock. */
  at: number;
  /** `held`: it may hold a secret, and the bot asks about it in Discord. */
  state: "sending" | "sent" | "failed" | "held";
  /** Why it failed, made to be read. */
  problem: string | null;
}

/** One of them, with where it goes. */
export interface Addressed extends Unsent {
  to: string;
}

/** How sending it ended, and the thread it is in by then. */
export interface Delivered {
  to: string;
  state: "sent" | "held" | "failed";
}

export interface Outbox {
  /** The same list again as long as nothing changed. */
  of(to: string): readonly Unsent[];
  /** With the clips and settings of the draft, which has none after that. Never rejects: why it failed is in `of`. */
  send(to: string, about: About, text: string): Promise<Delivered>;
  /** The same message once more. */
  retry(to: string, id: string): Promise<Delivered>;
  remove(to: string, ids: readonly string[]): void;
  /** Takes a clip out of a message that failed, and the message with the last of it. */
  leaveOut(to: string, id: string, clipId: string): void;
  /** What failed or is held, for every thread there is, oldest first. The same list like with `of`. */
  stuck(): readonly Addressed[];
  /** Asks what became of those that can have arrived all the same. */
  check(): Promise<void>;
  /** The threads something was just sent to, or is being sent to. The same list like with `of`. */
  onItsWay(): readonly OnItsWay[];
  /** For what goes to a thread without being a message, like the answer to a question. */
  went(sent: OnItsWay): void;
  /** What is in the text box and was not sent. */
  draft(to: string): string;
  keepDraft(to: string, text: string): void;
  /** The clips that go with it. The same list like with `of`. */
  draftClips(to: string): readonly Clip[];
  /** One more of them, just recorded. */
  keepClip(to: string, sound: Blob, seconds: number): void;
  dropClip(to: string, clipId: string): void;
  /** What was chosen for the session that is about to start, only where it is not the default. The same object like with `of`. */
  draftSettings(to: string): ChosenSettings;
  /** Null for the default. */
  choose(to: string, setting: keyof ChosenSettings, value: string | null): void;
  /** Null when this device does not have it any more. */
  soundOf(clipId: string): Promise<Blob | null>;
  subscribe(listener: () => void): () => void;
}

/** What the server takes, in characters and not in the units of a JS string. */
export const MAX_CHARS = 16_000;

const UNSENT = "own-app:unsent:";
const DRAFT = "own-app:draft:";
const DRAFT_CLIPS = "own-app:draft-clips:";
const DRAFT_SETTINGS = "own-app:draft-settings:";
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
    /** What comes after `prefix`, for every key that starts with it. */
    under(prefix: string): string[] {
      const keys = new Set([...memory.keys()].filter((key) => memory.get(key) !== null));
      try {
        for (const key of Object.keys(localStorage)) if (!memory.has(key)) keys.add(key);
      } catch {
        // Then there is only what this page has.
      }
      return [...keys].filter((key) => key.startsWith(prefix)).map((key) => key.slice(prefix.length));
    },
  };
}

const STATES = new Set<unknown>(["sending", "sent", "failed", "held"]);
const isUnsent = (value: unknown): value is Unsent => {
  if (typeof value !== "object" || value === null) return false;
  const { id, text, at, state } = value as Partial<Record<keyof Unsent, unknown>>;
  return typeof id === "string" && typeof text === "string" && typeof at === "number" && STATES.has(state);
};

const isClip = (value: unknown): value is Clip => {
  if (typeof value !== "object" || value === null) return false;
  const { id, seconds, bytes } = value as Partial<Record<keyof Clip, unknown>>;
  return typeof id === "string" && typeof seconds === "number" && typeof bytes === "number";
};
const clipsIn = (value: unknown): Clip[] => (Array.isArray(value) ? value.filter(isClip) : []);

const SETTINGS = ["mode", "effort", "model"] as const satisfies readonly (keyof ChosenSettings)[];
const settingsIn = (value: unknown): ChosenSettings => {
  const all = (typeof value === "object" && value !== null ? value : {}) as Partial<Record<keyof ChosenSettings, unknown>>;
  return Object.fromEntries(SETTINGS.flatMap((name) => (typeof all[name] === "string" ? [[name, all[name]]] : [])));
};

/** Those from before this app kept a title, clips or settings still go where they were going. */
const whole = (message: Unsent): Unsent => ({
  ...message,
  title: message.title ?? "",
  repo: message.repo ?? "",
  clips: clipsIn(message.clips),
  settings: settingsIn(message.settings),
});

function parse(raw: string | null): unknown {
  try {
    return JSON.parse(raw ?? "null");
  } catch {
    return null;
  }
}
const listIn = (raw: string | null): unknown[] => {
  const list = parse(raw);
  return Array.isArray(list) ? list : [];
};
const messagesIn = (raw: string | null): Unsent[] => listIn(raw).filter(isUnsent).map(whole);

/** It was taken out in Discord, nobody answered there for 10 minutes, or the bot was started again meanwhile. */
export const LET_GO =
  "The bot asked in Discord whether this holds a secret. It got no go-ahead, so it does not have it any more. You can send it again.";

/** A clip this device lost, or can't read just now. */
export const lostClip = (nr: number, of: number): string =>
  `${of > 1 ? `Voice clip ${nr}` : "The voice clip"} can't be read on this device any more. Take it out, or try again.`;

/** With the thread when that is not where it was sent to. */
type Answer = SentResponse & { thread_id?: string };

/** What the bot gets to see of a message, next to its clips. */
export type Outgoing = Pick<Unsent, "id" | "text" | "settings">;

/** `find` gives what became of the message with this id, null when the bot has nothing like it. */
export function createOutbox(
  say: (to: string, message: Outgoing, clips: readonly Blob[]) => Promise<Answer>,
  find: (id: string) => Promise<Answer | null>,
): Outbox {
  const storage = createStorage();
  const sounds = createClipStore();
  const listeners = new Set<() => void>();
  /** What `of` gave, until something changes. */
  const shown = new Map<string, readonly Unsent[]>();
  /** The same for `draftClips`. */
  const drafted = new Map<string, readonly Clip[]>();
  /** And for `draftSettings`. */
  const chosen = new Map<string, ChosenSettings>();
  /** Messages this page is waiting for an answer about. */
  const inFlight = new Set<string>();
  /** By thread, what the bot took from this page a moment ago. */
  const taken = new Map<string, OnItsWay>();
  let stuck: readonly Addressed[] | null = null;
  let onItsWay: readonly OnItsWay[] | null = null;

  const tell = () => {
    stuck = null;
    onItsWay = null;
    for (const listener of listeners) listener();
  };
  const went = (sent: OnItsWay) => {
    for (const [id, { at }] of taken) if (at !== null && sent.at !== null && sent.at - at > COUNTS_FOR) taken.delete(id);
    taken.set(sent.threadId, sent);
    tell();
  };
  // From storage every time: another tab can have changed it.
  const load = (to: string) =>
    messagesIn(storage.read(UNSENT + to)).filter((m) => m.state !== "sent" || Date.now() - m.at < SENT_FOR);
  const change = (to: string, next: (list: Unsent[]) => Unsent[]) => {
    const list = next(load(to));
    storage.write(UNSENT + to, list.length > 0 ? JSON.stringify(list) : null);
    shown.delete(to);
    tell();
  };
  /** Out of the storage too: nobody opens those threads again just for that. */
  const sweep = () => {
    for (const to of storage.under(UNSENT)) {
      if (messagesIn(storage.read(UNSENT + to)).length > load(to).length) change(to, (list) => list);
    }
  };
  sweep();
  window.addEventListener("storage", ({ key }) => {
    if (key !== null && ![UNSENT, DRAFT_CLIPS, DRAFT_SETTINGS].some((prefix) => key.startsWith(prefix))) return;
    shown.clear();
    drafted.clear();
    chosen.clear();
    tell();
  });

  const loadClips = (to: string) => clipsIn(parse(storage.read(DRAFT_CLIPS + to)));
  const changeClips = (to: string, next: (clips: Clip[]) => Clip[]) => {
    const clips = next(loadClips(to));
    storage.write(DRAFT_CLIPS + to, clips.length > 0 ? JSON.stringify(clips) : null);
    drafted.delete(to);
    tell();
  };
  const loadSettings = (to: string) => settingsIn(parse(storage.read(DRAFT_SETTINGS + to)));
  const keepSettings = (to: string, settings: ChosenSettings) => {
    storage.write(DRAFT_SETTINGS + to, Object.keys(settings).length > 0 ? JSON.stringify(settings) : null);
    chosen.delete(to);
    tell();
  };
  const drop = (clips: readonly Clip[]) => {
    if (clips.length > 0) void sounds.drop(clips.map((clip) => clip.id));
  };
  // Of what was thrown away while its sound could not be.
  void sounds.sweep((id) =>
    [
      ...storage.under(DRAFT_CLIPS).flatMap(loadClips),
      ...storage.under(UNSENT).flatMap((to) => load(to).flatMap((m) => (m.state === "sent" ? [] : m.clips))),
    ].some((clip) => clip.id === id),
  );

  /** The bot has it. Gives where it is now. */
  function arrived(to: string, message: Unsent, { state, at, thread_id: thread = to }: Answer): string {
    const { id, title, repo } = message;
    if (state === "sent") {
      went({ threadId: thread, title, repo, at });
      drop(message.clips);
    }
    if (thread === to) change(to, (list) => list.map((m) => (m.id === id ? { ...m, state, problem: null } : m)));
    else {
      // First there and then gone here, so it is never in neither.
      change(thread, (list) => [...list.filter((m) => m.id !== id), { ...message, state, problem: null }]);
      change(to, (list) => list.filter((m) => m.id !== id));
    }
    return thread;
  }

  /** The bot takes one message with voice at a time from a device. */
  let voice: Promise<unknown> = Promise.resolve();
  function speak(to: string, message: Unsent, again: boolean): Promise<Answer> {
    const { id, clips } = message;
    const mine = voice.then(async () => {
      // It may have arrived all the same, and then there is nothing to upload.
      const before = again ? await find(id).catch(() => null) : null;
      if (before) return before;
      const found = await Promise.all(clips.map((clip) => sounds.get(clip.id)));
      const lost = found.indexOf(null);
      if (lost >= 0) throw new Unsendable(lostClip(lost + 1, clips.length));
      return say(to, message, found.filter((sound) => sound !== null));
    });
    voice = mine.catch(() => {});
    return mine;
  }

  async function deliver(to: string, message: Unsent, again = false): Promise<Delivered> {
    const { id, clips } = message;
    /** Not when it is gone by now: its event came before the answer did. */
    const become = (how: Pick<Unsent, "state" | "problem">) =>
      change(to, (list) => list.map((m) => (m.id === id ? { ...m, ...how } : m)));
    inFlight.add(id);
    become({ state: "sending", problem: null });
    try {
      const answer = await (clips.length > 0 ? speak(to, message, again) : say(to, message, []));
      inFlight.delete(id);
      return { to: arrived(to, message, answer), state: answer.state };
    } catch (error) {
      inFlight.delete(id);
      become({ state: "failed", problem: whyNotSent(error) });
      return { to, state: "failed" };
    }
  }

  function of(to: string): readonly Unsent[] {
    let list = shown.get(to);
    if (!list) {
      // Nobody is waiting for the answer any more: the page went away meanwhile.
      list = load(to).map((m) =>
        m.state === "sending" && !inFlight.has(m.id) ? { ...m, state: "failed", problem: whyNotSent(null) } : m,
      );
      shown.set(to, list);
    }
    return list;
  }
  const everything = (): Addressed[] =>
    storage.under(UNSENT).flatMap((to) => of(to).map((m) => ({ ...m, to }))).sort((a, b) => a.at - b.at);

  const isStuck = ({ state }: Unsent) => state === "failed" || state === "held";

  return {
    of,
    stuck: () => (stuck ??= everything().filter(isStuck)),
    async check() {
      for (const { to, ...message } of everything()) {
        const { id, state, problem } = message;
        if (state !== "held" && !(state === "failed" && problem === UNKNOWN)) continue;
        const answer = await find(id).catch(() => undefined);
        // It was sent again or removed while we asked, or nobody answered.
        if (answer === undefined || inFlight.has(id) || !load(to).some((m) => m.id === id)) continue;
        if (answer?.state === "sent") arrived(to, message, answer);
        else if (answer === null && state === "held") {
          change(to, (list) => list.map((m) => (m.id === id ? { ...m, state: "failed", problem: LET_GO } : m)));
        }
      }
    },
    onItsWay: () =>
      (onItsWay ??= [
        ...new Map([
          ...taken,
          // From an ask screen there is no thread yet, so there is nothing to show as working.
          ...everything()
            .filter((m) => m.state === "sending" && /^\d+$/.test(m.to))
            .map(({ to, title, repo }) => [to, { threadId: to, title, repo, at: null }] as const),
        ]).values(),
      ]),
    went,
    async send(to, { title, repo }, text) {
      const clips = loadClips(to);
      const message: Unsent = {
        title, repo, id: newId(), text, clips, settings: loadSettings(to), at: Date.now(), state: "sending", problem: null,
      };
      sweep();
      inFlight.add(message.id);
      change(to, (list) => [...list, message]);
      if (clips.length > 0) changeClips(to, () => []);
      if (Object.keys(message.settings).length > 0) keepSettings(to, {});
      return deliver(to, message);
    },
    async retry(to, id) {
      const message = load(to).find((m) => m.id === id);
      return message && !inFlight.has(id) ? deliver(to, message, true) : { to, state: "failed" };
    },
    remove(to, ids) {
      const gone = load(to).filter((m) => ids.includes(m.id));
      if (gone.length === 0) return;
      change(to, (list) => list.filter((m) => !ids.includes(m.id)));
      drop(gone.flatMap((m) => m.clips));
    },
    leaveOut(to, id, clipId) {
      if (inFlight.has(id)) return;
      change(to, (list) =>
        list
          .map((m) => (m.id === id ? { ...m, clips: m.clips.filter((clip) => clip.id !== clipId) } : m))
          .filter((m) => m.id !== id || m.text !== "" || m.clips.length > 0),
      );
      void sounds.drop([clipId]);
    },
    draft: (to) => storage.read(DRAFT + to) ?? "",
    keepDraft: (to, text) => storage.write(DRAFT + to, text === "" ? null : text),
    draftClips(to) {
      let clips = drafted.get(to);
      if (!clips) drafted.set(to, (clips = loadClips(to)));
      return clips;
    },
    keepClip(to, sound, seconds) {
      const clip: Clip = { id: newId(), seconds, bytes: sound.size };
      // Named before it is stored, so no other tab takes it for one that nothing refers to.
      changeClips(to, (clips) => [...clips, clip]);
      void sounds.put(clip.id, sound).then((stays) => {
        if (!stays) changeClips(to, (clips) => clips.map((c) => (c.id === clip.id ? { ...c, fleeting: true } : c)));
      });
    },
    dropClip(to, clipId) {
      changeClips(to, (clips) => clips.filter((clip) => clip.id !== clipId));
      void sounds.drop([clipId]);
    },
    draftSettings(to) {
      let settings = chosen.get(to);
      if (!settings) chosen.set(to, (settings = loadSettings(to)));
      return settings;
    },
    choose(to, setting, value) {
      const { [setting]: _, ...others } = loadSettings(to);
      keepSettings(to, value === null ? others : { ...others, [setting]: value });
    },
    soundOf: (clipId) => sounds.get(clipId),
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
