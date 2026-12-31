import type { ChosenSettings, FileKind, HoldChoice, HoldQuestion, SentResponse } from "../../contract";
import type { Clip } from "./clips";
import { type Attached, FULL as FULL_OF_FILES, kindOf, MAX_FILES, NoFile, take, unknownKind } from "./files";
import { createKeep } from "./kept";
import { COUNTS_FOR, type OnItsWay } from "./overlay";
import { clipsOf, MAX_REMARKS, type Piece, type Remark, type Remarks } from "./pieces";
import { canBePicture, FULL, MAX_PICTURES, NoPicture, type Picture, prepare } from "./pictures";
import { Refused, UNKNOWN, Unsendable, whyNotSent } from "./refused";
import { SETTINGS } from "./settings";
import { createStorage } from "./storage";

/*
 * What this device still has to say. It lives outside the pages, so a message
 * goes on being sent when you look at something else, and in localStorage, so
 * it is still there after the phone threw the page away. Of a voice clip, a
 * picture or a file only the facts are here, the rest of it is in kept.ts.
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
  /** Empty when it is only voice, pictures or files. */
  text: string;
  /** In the order they go in, after the text. Once it is sent their sound is gone. */
  clips: readonly Clip[];
  /** After those. They stay here until the thread has the message, so they never blink. */
  pictures: readonly Picture[];
  /** And last. */
  files: readonly Attached[];
  /** What is said about parts of an answer. The text is then what is about none of them. */
  remarks: Remarks | null;
  /** What the session it starts gets. They belong to the message, so another try asks for the same. */
  settings: ChosenSettings;
  /** It stops what the session does then. Another try asks for the same. */
  interrupt: boolean;
  /** These are other words for a message that waits, and nothing new to the session. */
  rewords: Reworded | null;
  /** The suggested reply it was made from. The bot takes it only while that one still stands. */
  suggested: string | null;
  /** Milliseconds, on this device's clock. */
  at: number;
  /** `held`: it may hold a secret, and the bot asks about it first. */
  state: "sending" | "sent" | "failed" | "held";
  /** Why it failed, made to be read. */
  problem: string | null;
  /** It failed, and only you can say whether it should still go: things are different by now. */
  asks: boolean;
  /** What the bot asks while it is held. Null when it can't say that yet. */
  question: HoldQuestion | null;
}

/** A message that waits, as it was when its words were changed here. */
export interface Reworded {
  message: string;
  revision: number;
}

/** One of them, with where it goes. */
export interface Addressed extends Unsent {
  to: string;
}

/** How a message from the text box goes, next to its words. */
export interface How {
  interrupt?: boolean;
  suggested?: string | null;
}

/** How sending it ended, and the thread it is in by then. */
export interface Delivered {
  to: string;
  state: "sent" | "held" | "failed";
}

/** Pictures and files on their way into a draft. */
export interface Adding {
  /** How many are still being made ready. The draft can't be sent before that. */
  count: number;
  /** Why something was not added, or null. */
  notice: string | null;
}

export interface Outbox {
  /** The same list again as long as nothing changed. */
  of(to: string): readonly Unsent[];
  /** With the clips, pictures, files and settings of the draft, which has none after that. Never rejects: why it failed is in `of`. */
  send(to: string, about: About, text: string, how?: How): Promise<Delivered>;
  /** Other words for one that waits, sent like a message of their own. Gone from here once the bot has them. */
  reword(to: string, about: About, what: Reworded, text: string): Promise<Delivered>;
  /** The same message once more. */
  retry(to: string, id: string): Promise<Delivered>;
  remove(to: string, ids: readonly string[]): void;
  /** Takes a clip, a picture, a file or a remark out of a message that failed, and the message with the last of it. */
  leaveOut(to: string, id: string, partId: string): void;
  /** What failed or is held, for every thread there is, oldest first. The same list like with `of`. */
  stuck(): readonly Addressed[];
  /** Asks what became of those that can have arrived all the same. */
  check(): Promise<void>;
  /**
   * Answers what the bot asks about one that is held. Rejects when that did not
   * count, and gives null when nothing is asked any more. `tap`: the same one
   * again for another try.
   */
  answer(to: string, id: string, tap: string, choice: HoldChoice): Promise<Delivered | null>;
  /** The threads something was just sent to, or is being sent to. The same list like with `of`. */
  onItsWay(): readonly OnItsWay[];
  /** For what goes to a thread without being a message, like the answer to a question. */
  went(sent: OnItsWay): void;
  /** What is in the text box and was not sent. */
  draft(to: string): string;
  keepDraft(to: string, text: string): void;
  /** The suggested reply it was made from, or null. Forgotten with the last of the text. */
  draftFrom(to: string): string | null;
  /** The draft is this suggested reply now. */
  takeSuggested(to: string, suggested: { id: string; text: string }): void;
  /** Whether you said that you write your own instead of this one. */
  isPutAway(to: string, suggested: string): boolean;
  putAway(to: string, suggested: string): void;
  /** Puts words you had sent back in the text box, after what is in it. */
  putBack(to: string, text: string): void;
  /** How often that was done: another number says that the draft changed under the text box. */
  timesPutBack(to: string): number;
  /** The clips that go with it. The same list like with `of`. */
  draftClips(to: string): readonly Clip[];
  /** One more of them, just recorded. */
  keepClip(to: string, sound: Blob, seconds: number): void;
  dropClip(to: string, clipId: string): void;
  /** What you said about parts of one answer. The same object like with `of`. */
  draftRemarks(to: string): Remarks | null;
  /**
   * Says this about a piece, in the place of what was said about it. Without a
   * word there is no remark. Nothing happens while there are some on another answer.
   */
  remark(to: string, answer: number, piece: Piece, text: string): void;
  /** The same, with a clip that was just recorded. */
  remarkClip(to: string, answer: number, piece: Piece, sound: Blob, seconds: number): void;
  /** All of them without `piece`. */
  dropRemarks(to: string, piece?: Piece): void;
  /** The pictures that go with it. The same list like with `of`. */
  draftPictures(to: string): readonly Picture[];
  /** The files that go with it. The same list like with `of`. */
  draftFiles(to: string): readonly Attached[];
  /**
   * Makes these ready and adds them, also when you look at something else
   * meanwhile. `kinds`: the files the bot takes, and without one only pictures.
   */
  add(to: string, files: readonly File[], kinds: readonly FileKind[]): void;
  /** How far that is. The same object like with `of`. */
  adding(to: string): Adding;
  dropPicture(to: string, pictureId: string): void;
  dropFile(to: string, fileId: string): void;
  /** What was chosen for the session that is about to start, only where it is not the default. The same object like with `of`. */
  draftSettings(to: string): ChosenSettings;
  /** Null for the default. */
  choose(to: string, setting: keyof ChosenSettings, value: string | null): void;
  /** Null when this device does not have it any more. */
  soundOf(clipId: string): Promise<Blob | null>;
  /** The same. */
  pictureOf(pictureId: string): Promise<Blob | null>;
  subscribe(listener: () => void): () => void;
}

/** What the server takes, in characters and not in the units of a JS string. */
export const MAX_CHARS = 16_000;

export const NOT_ADDING: Adding = { count: 0, notice: null };

const UNSENT = "own-app:unsent:";
const DRAFT = "own-app:draft:";
const DRAFT_CLIPS = "own-app:draft-clips:";
const DRAFT_PICTURES = "own-app:draft-pictures:";
const DRAFT_FILES = "own-app:draft-files:";
const DRAFT_REMARKS = "own-app:draft-remarks:";
const DRAFT_SETTINGS = "own-app:draft-settings:";
const DRAFT_FROM = "own-app:draft-from:";
const PUT_AWAY = "own-app:put-away:";
/** By then its event would have come. A bot that keeps no log never sends one. */
const SENT_FOR = 10 * 60_000;

/** No `randomUUID`: a browser only has that on https, and this page is plain http. */
export const newId = (): string =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");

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

const isPicture = (value: unknown): value is Picture => {
  if (typeof value !== "object" || value === null) return false;
  const { id, width, height, bytes } = value as Partial<Record<keyof Picture, unknown>>;
  return typeof id === "string" && [width, height, bytes].every((number) => typeof number === "number");
};
const picturesIn = (value: unknown): Picture[] => (Array.isArray(value) ? value.filter(isPicture) : []);

const isFile = (value: unknown): value is Attached => {
  if (typeof value !== "object" || value === null) return false;
  const { id, name, bytes } = value as Partial<Record<keyof Attached, unknown>>;
  return typeof id === "string" && typeof name === "string" && typeof bytes === "number";
};
const filesIn = (value: unknown): Attached[] => (Array.isArray(value) ? value.filter(isFile) : []);

const remarksIn = (value: unknown): Remarks | null => {
  if (typeof value !== "object" || value === null) return null;
  const { answer, items } = value as Partial<Record<keyof Remarks, unknown>>;
  if (typeof answer !== "number" || !Array.isArray(items)) return null;
  const read = items.flatMap((item: Partial<Record<keyof Remark, unknown>> | null): Remark[] => {
    const piece = item?.piece as Partial<Record<keyof Piece, unknown>> | undefined;
    if (typeof item?.id !== "string" || typeof piece?.from !== "number" || typeof piece.text !== "string") return [];
    const text = typeof item.text === "string" ? item.text : "";
    const clip = isClip(item.clip) ? item.clip : null;
    return text !== "" || clip ? [{ id: item.id, piece: { from: piece.from, text: piece.text }, text, clip }] : [];
  });
  return read.length > 0 ? { answer, items: read } : null;
};

const settingsIn = (value: unknown): ChosenSettings => {
  const all = (typeof value === "object" && value !== null ? value : {}) as Partial<Record<keyof ChosenSettings, unknown>>;
  return Object.fromEntries(SETTINGS.flatMap(({ name }) => (typeof all[name] === "string" ? [[name, all[name]]] : [])));
};

const rewordsIn = (value: unknown): Reworded | null => {
  if (typeof value !== "object" || value === null) return null;
  const { message, revision } = value as Partial<Record<keyof Reworded, unknown>>;
  return typeof message === "string" && typeof revision === "number" ? { message, revision } : null;
};

/** Those from before this app kept all of it still go where they were going. */
const whole = (message: Unsent): Unsent => ({
  ...message,
  title: message.title ?? "",
  repo: message.repo ?? "",
  clips: clipsIn(message.clips),
  pictures: picturesIn(message.pictures),
  files: filesIn(message.files),
  remarks: remarksIn(message.remarks),
  settings: settingsIn(message.settings),
  interrupt: message.interrupt === true,
  rewords: rewordsIn(message.rewords),
  suggested: typeof message.suggested === "string" ? message.suggested : null,
  asks: message.asks === true,
  question: message.question ?? null,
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

/** Nobody answered for 10 minutes, the bot was started again meanwhile, or it could not ask on. */
export const LET_GO =
  "This was not sent: it waited for an answer about a secret, and the bot does not have it any more. You can send it again.";

/** A clip this device lost, or can't read just now. */
export const lostClip = (nr: number, of: number): string =>
  `${of > 1 ? `Voice clip ${nr}` : "The voice clip"} can't be read on this device any more. Take it out, or try again.`;

/** The same for a picture. */
export const lostPicture = (nr: number, of: number): string =>
  `${of > 1 ? `Picture ${nr}` : "The picture"} can't be read on this device any more. Take it out, or try again.`;

/** And for a file. */
export const lostFile = (nr: number, of: number): string =>
  `${of > 1 ? `File ${nr}` : "The file"} can't be read on this device any more. Take it out, or try again.`;

/** With the thread when that is not where it was sent to. */
type Answer = SentResponse & { thread_id?: string };

const same = (a: HoldQuestion | null, b: HoldQuestion | null): boolean => a?.hold === b?.hold;

/** What the bot gets to see of a message, next to what goes with it. */
export type Outgoing = Pick<Unsent, "id" | "text" | "remarks" | "settings" | "interrupt" | "rewords" | "suggested">;

/** What goes with a message, in the order it was added in. The clips of remarks come after the others. */
export interface Parts {
  clips: readonly Blob[];
  pictures: readonly Blob[];
  files: readonly { data: Blob; name: string }[];
}

const allClips = ({ clips, remarks }: Pick<Unsent, "clips" | "remarks">): Clip[] => [...clips, ...clipsOf(remarks)];

/** `find` gives what became of the message with this id, null when the bot has nothing like it. */
export function createOutbox(
  say: (to: string, message: Outgoing, parts: Parts) => Promise<Answer>,
  find: (id: string) => Promise<Answer | null>,
  reply: (id: string, tap: string, hold: string, choice: HoldChoice) => Promise<Answer>,
): Outbox {
  const storage = createStorage();
  const sounds = createKeep("clips");
  const photos = createKeep("pictures");
  const papers = createKeep("files");
  const listeners = new Set<() => void>();
  /** What `of` gave, until something changes. */
  const shown = new Map<string, readonly Unsent[]>();
  /** The same for `draftClips`. */
  const drafted = new Map<string, readonly Clip[]>();
  /** For `draftPictures`. */
  const attached = new Map<string, readonly Picture[]>();
  /** For `draftFiles`. */
  const enclosed = new Map<string, readonly Attached[]>();
  const adding = new Map<string, Adding>();
  /** For `draftRemarks`. */
  const remarked = new Map<string, Remarks | null>();
  /** And for `draftSettings`. */
  const chosen = new Map<string, ChosenSettings>();
  const backs = new Map<string, number>();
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
      const left = new Set(load(to).map((m) => m.id));
      const over = messagesIn(storage.read(UNSENT + to)).filter((m) => !left.has(m.id));
      if (over.length === 0) continue;
      change(to, (list) => list);
      drop(over);
    }
  };
  /** What went with messages that are gone. */
  const drop = (messages: readonly Pick<Unsent, "clips" | "pictures" | "files" | "remarks">[]) => {
    void sounds.drop(messages.flatMap((m) => allClips(m).map((clip) => clip.id)));
    void photos.drop(messages.flatMap((m) => m.pictures.map((picture) => picture.id)));
    void papers.drop(messages.flatMap((m) => m.files.map((file) => file.id)));
  };
  sweep();
  window.addEventListener("storage", ({ key }) => {
    const ours = [UNSENT, DRAFT_CLIPS, DRAFT_PICTURES, DRAFT_FILES, DRAFT_REMARKS, DRAFT_SETTINGS];
    if (key !== null && !ours.some((prefix) => key.startsWith(prefix))) return;
    shown.clear();
    drafted.clear();
    attached.clear();
    enclosed.clear();
    remarked.clear();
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
  const loadPictures = (to: string) => picturesIn(parse(storage.read(DRAFT_PICTURES + to)));
  const changePictures = (to: string, next: (pictures: Picture[]) => Picture[]) => {
    const pictures = next(loadPictures(to));
    storage.write(DRAFT_PICTURES + to, pictures.length > 0 ? JSON.stringify(pictures) : null);
    attached.delete(to);
    tell();
  };
  const loadFiles = (to: string) => filesIn(parse(storage.read(DRAFT_FILES + to)));
  const changeFiles = (to: string, next: (files: Attached[]) => Attached[]) => {
    const files = next(loadFiles(to));
    storage.write(DRAFT_FILES + to, files.length > 0 ? JSON.stringify(files) : null);
    enclosed.delete(to);
    tell();
  };
  const loadRemarks = (to: string) => remarksIn(parse(storage.read(DRAFT_REMARKS + to)));
  const changeRemarks = (to: string, next: Remarks | null) => {
    storage.write(DRAFT_REMARKS + to, next && next.items.length > 0 ? JSON.stringify(next) : null);
    remarked.delete(to);
    tell();
  };
  /** Gives whether it is there now. */
  function putRemark(to: string, answer: number, piece: Piece, said: Pick<Remark, "text" | "clip">): boolean {
    const before = loadRemarks(to);
    if (before && before.answer !== answer) return false;
    const items = before?.items ?? [];
    const was = items.find((one) => one.piece.from === piece.from);
    if (!was && items.length >= MAX_REMARKS) return false;
    const others = items.filter((one) => one !== was);
    const keeps = said.text.trim() !== "" || said.clip !== null;
    const now = keeps ? [...others, { id: was?.id ?? newId(), piece, ...said }] : others;
    changeRemarks(to, { answer, items: now.sort((a, b) => a.piece.from - b.piece.from) });
    if (was?.clip) void sounds.drop([was.clip.id]);
    return keeps;
  }
  const addingTo = (to: string) => adding.get(to) ?? NOT_ADDING;
  const changeAdding = (to: string, next: Partial<Adding>) => {
    const now = { ...addingTo(to), ...next };
    if (now.count === 0 && now.notice === null) adding.delete(to);
    else adding.set(to, now);
    tell();
  };
  /** One at a time for the whole app: a large photo takes a lot of memory while it is open. */
  let line: Promise<void> = Promise.resolve();
  async function addPicture(to: string, file: File) {
    if (loadPictures(to).length >= MAX_PICTURES) throw new NoPicture(FULL);
    const { data, width, height } = await prepare(file);
    const picture: Picture = { id: newId(), width, height, bytes: data.size };
    changePictures(to, (pictures) => [...pictures, picture]);
    void photos.put(picture.id, data).then((stays) => {
      if (!stays) changePictures(to, (all) => all.map((p) => (p.id === picture.id ? { ...p, fleeting: true } : p)));
    });
  }
  async function addFile(to: string, file: File, kind: FileKind) {
    if (loadFiles(to).length >= MAX_FILES) throw new NoFile(FULL_OF_FILES);
    const data = await take(file, kind);
    const one: Attached = { id: newId(), name: file.name, bytes: data.size };
    changeFiles(to, (files) => [...files, one]);
    void papers.put(one.id, data).then((stays) => {
      if (!stays) changeFiles(to, (all) => all.map((f) => (f.id === one.id ? { ...f, fleeting: true } : f)));
    });
  }
  /** A picture is made ready like every other, also when it was picked as a file. */
  async function add(to: string, file: File, kinds: readonly FileKind[]) {
    const kind = kindOf(file, kinds);
    if (kind && !kind.endings.includes(".png")) return addFile(to, file, kind);
    if (!canBePicture(file)) throw kinds.length > 0 ? unknownKind(file) : new NoPicture("Only pictures can go with a message.");
    try {
      await addPicture(to, file);
    } catch (error) {
      // Nobody said that it is one, so that it can't be opened as one says nothing.
      throw kinds.length > 0 && !kind && file.type === "" && loadPictures(to).length < MAX_PICTURES ? unknownKind(file) : error;
    }
  }
  const loadSettings = (to: string) => settingsIn(parse(storage.read(DRAFT_SETTINGS + to)));
  const keepSettings = (to: string, settings: ChosenSettings) => {
    storage.write(DRAFT_SETTINGS + to, Object.keys(settings).length > 0 ? JSON.stringify(settings) : null);
    chosen.delete(to);
    tell();
  };
  // Of what was thrown away while its sound, its pictures or its files could not be.
  void sounds.sweep((id) =>
    [
      ...storage.under(DRAFT_CLIPS).flatMap(loadClips),
      ...storage.under(DRAFT_REMARKS).flatMap((to) => clipsOf(loadRemarks(to))),
      ...storage.under(UNSENT).flatMap((to) => load(to).flatMap((m) => (m.state === "sent" ? [] : allClips(m)))),
    ].some((clip) => clip.id === id),
  );
  void photos.sweep((id) =>
    [
      ...storage.under(DRAFT_PICTURES).flatMap(loadPictures),
      ...storage.under(UNSENT).flatMap((to) => load(to).flatMap((m) => m.pictures)),
    ].some((picture) => picture.id === id),
  );
  void papers.sweep((id) =>
    [
      ...storage.under(DRAFT_FILES).flatMap(loadFiles),
      ...storage.under(UNSENT).flatMap((to) => load(to).flatMap((m) => (m.state === "sent" ? [] : m.files))),
    ].some((file) => file.id === id),
  );

  /** The bot has it. Gives where it is now. */
  function arrived(to: string, message: Unsent, { state, at, question, thread_id: thread = to }: Answer): string {
    const { id, title, repo } = message;
    const now: Unsent = { ...message, state, problem: null, asks: false, question };
    if (state === "sent" && message.rewords) {
      // The message they are for is in the thread already, and says them now.
      change(to, (list) => list.filter((m) => m.id !== id));
      return to;
    }
    if (state === "sent") {
      went({ threadId: thread, title, repo, at });
      void sounds.drop(allClips(message).map((clip) => clip.id));
      void papers.drop(message.files.map((file) => file.id));
    }
    if (thread === to) change(to, (list) => list.map((m) => (m.id === id ? now : m)));
    else {
      // First there and then gone here, so it is never in neither.
      change(thread, (list) => [...list.filter((m) => m.id !== id), now]);
      change(to, (list) => list.filter((m) => m.id !== id));
    }
    return thread;
  }

  /** The bot takes one message with more than words at a time from a device. */
  let uploads: Promise<unknown> = Promise.resolve();
  function upload(to: string, message: Unsent, again: boolean): Promise<Answer> {
    const { id } = message;
    const all = async (keep: typeof sounds, parts: readonly { id: string }[], lost: typeof lostClip) => {
      const found = await Promise.all(parts.map((part) => keep.get(part.id)));
      const gone = found.indexOf(null);
      if (gone >= 0) throw new Unsendable(lost(gone + 1, parts.length));
      return found.filter((part) => part !== null);
    };
    const mine = uploads.then(async () => {
      // It may have arrived all the same, and then there is nothing to upload.
      const before = again ? await find(id).catch(() => null) : null;
      if (before) return before;
      const clips = await all(sounds, allClips(message), lostClip);
      const pictures = await all(photos, message.pictures, lostPicture);
      const files = await all(papers, message.files, lostFile);
      return say(to, message, { clips, pictures, files: message.files.map(({ name }, at) => ({ name, data: files[at]! })) });
    });
    uploads = mine.catch(() => {});
    return mine;
  }

  async function deliver(to: string, message: Unsent, again = false): Promise<Delivered> {
    const { id, pictures, files } = message;
    /** Not when it is gone by now: its event came before the answer did. */
    const become = (how: Pick<Unsent, "state" | "problem" | "asks"> & Partial<Unsent>) =>
      change(to, (list) => list.map((m) => (m.id === id ? { ...m, ...how } : m)));
    inFlight.add(id);
    become({ state: "sending", problem: null, asks: false });
    try {
      const answer = await (allClips(message).length + pictures.length + files.length > 0
        ? upload(to, message, again)
        : say(to, message, { clips: [], pictures: [], files: [] }));
      inFlight.delete(id);
      return { to: arrived(to, message, answer), state: answer.state };
    } catch (error) {
      inFlight.delete(id);
      // It answered something that is not the latest any more. Another try is one you decided on, so
      // it goes as words of your own.
      const passed = message.suggested !== null && error instanceof Refused && error.code === "stale";
      become({ state: "failed", problem: whyNotSent(error), asks: passed, ...(passed && { suggested: null }) });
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

  /** Puts it on the list and sends it. */
  function start(to: string, message: Pick<Unsent, "title" | "repo" | "text"> & Partial<Unsent>): Promise<Delivered> {
    const whole: Unsent = {
      clips: [], pictures: [], files: [], remarks: null, settings: {}, interrupt: false, rewords: null, suggested: null, ...message,
      id: newId(), at: Date.now(), state: "sending", problem: null, asks: false, question: null,
    };
    inFlight.add(whole.id);
    change(to, (list) => [...list, whole]);
    return deliver(to, whole);
  }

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
        // Another question may have come after the first, or it was answered in Discord.
        if (answer?.state === "sent" || (answer && (state !== "held" || !same(message.question, answer.question)))) {
          arrived(to, message, answer);
        } else if (answer === null && state === "held") {
          change(to, (list) => list.map((m) => (m.id === id ? { ...m, state: "failed", problem: LET_GO } : m)));
        }
      }
    },
    async answer(to, id, tap, choice) {
      const message = load(to).find((m) => m.id === id);
      if (!message?.question) return null;
      const answer = await reply(id, tap, message.question.hold, choice);
      if (!load(to).some((m) => m.id === id)) return null;
      return { to: arrived(to, message, answer), state: answer.state };
    },
    onItsWay: () =>
      (onItsWay ??= [
        ...new Map([
          ...taken,
          // From an ask screen there is no thread yet, so there is nothing to show as working.
          ...everything()
            .filter((m) => m.state === "sending" && m.rewords === null && /^\d+$/.test(m.to))
            .map(({ to, title, repo }) => [to, { threadId: to, title, repo, at: null }] as const),
        ]).values(),
      ]),
    went,
    async send(to, { title, repo }, text, { interrupt = false, suggested = null } = {}) {
      const [clips, pictures, files, settings] = [loadClips(to), loadPictures(to), loadFiles(to), loadSettings(to)];
      const remarks = loadRemarks(to);
      sweep();
      // With remarks it is an answer of your own, also when these words were suggested.
      const from = remarks ? null : suggested;
      const sent = start(to, { title, repo, text, clips, pictures, files, remarks, settings, interrupt, suggested: from });
      if (clips.length > 0) changeClips(to, () => []);
      if (pictures.length > 0) changePictures(to, () => []);
      if (files.length > 0) changeFiles(to, () => []);
      if (remarks) changeRemarks(to, null);
      changeAdding(to, { notice: null });
      if (Object.keys(settings).length > 0) keepSettings(to, {});
      return sent;
    },
    async reword(to, { title, repo }, rewords, text) {
      // Those that did not get through are for the same message, so these come in their place.
      const before = load(to).filter((m) => m.rewords?.message === rewords.message && !inFlight.has(m.id));
      if (before.length > 0) change(to, (list) => list.filter((m) => !before.some(({ id }) => id === m.id)));
      return start(to, { title, repo, text, rewords });
    },
    async retry(to, id) {
      const message = load(to).find((m) => m.id === id);
      return message && !inFlight.has(id) ? deliver(to, message, true) : { to, state: "failed" };
    },
    remove(to, ids) {
      const gone = load(to).filter((m) => ids.includes(m.id));
      if (gone.length === 0) return;
      change(to, (list) => list.filter((m) => !ids.includes(m.id)));
      drop(gone);
    },
    leaveOut(to, id, partId) {
      if (inFlight.has(id)) return;
      const others = (part: { id: string }) => part.id !== partId;
      const less = (m: Unsent): Unsent => ({
        ...m,
        clips: m.clips.filter(others),
        pictures: m.pictures.filter(others),
        files: m.files.filter(others),
        remarks: m.remarks && remarksIn({ ...m.remarks, items: m.remarks.items.filter(others) }),
      });
      const message = load(to).find((m) => m.id === id);
      change(to, (list) =>
        list
          .map((m) => (m.id === id ? less(m) : m))
          .filter((m) => m.id !== id || m.text !== "" || m.remarks || m.clips.length + m.pictures.length + m.files.length > 0),
      );
      void sounds.drop([partId, ...(message?.remarks?.items ?? []).flatMap((one) => (one.id === partId && one.clip ? [one.clip.id] : []))]);
      void photos.drop([partId]);
      void papers.drop([partId]);
    },
    draft: (to) => storage.read(DRAFT + to) ?? "",
    keepDraft(to, text) {
      storage.write(DRAFT + to, text === "" ? null : text);
      if (text.trim() === "") storage.write(DRAFT_FROM + to, null);
    },
    draftFrom: (to) => storage.read(DRAFT_FROM + to),
    takeSuggested(to, { id, text }) {
      storage.write(DRAFT + to, text);
      storage.write(DRAFT_FROM + to, id);
    },
    isPutAway: (to, suggested) => storage.read(PUT_AWAY + to) === suggested,
    putAway(to, suggested) {
      storage.write(PUT_AWAY + to, suggested);
      tell();
    },
    putBack(to, text) {
      const draft = storage.read(DRAFT + to) ?? "";
      storage.write(DRAFT + to, draft.trim() === "" ? text : `${draft.trimEnd()}\n\n${text}`);
      backs.set(to, (backs.get(to) ?? 0) + 1);
      tell();
    },
    timesPutBack: (to) => backs.get(to) ?? 0,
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
    draftRemarks(to) {
      let remarks = remarked.get(to);
      if (remarks === undefined) remarked.set(to, (remarks = loadRemarks(to)));
      return remarks;
    },
    remark: (to, answer, piece, text) => void putRemark(to, answer, piece, { text, clip: null }),
    remarkClip(to, answer, piece, sound, seconds) {
      const clip: Clip = { id: newId(), seconds, bytes: sound.size };
      if (!putRemark(to, answer, piece, { text: "", clip })) return;
      void sounds.put(clip.id, sound).then((stays) => {
        const now = stays ? null : loadRemarks(to);
        if (!now) return;
        const items = now.items.map((one): Remark => (one.clip?.id === clip.id ? { ...one, clip: { ...clip, fleeting: true } } : one));
        changeRemarks(to, { ...now, items });
      });
    },
    dropRemarks(to, piece) {
      const before = loadRemarks(to);
      if (!before) return;
      const gone = before.items.filter((one) => !piece || one.piece.from === piece.from);
      changeRemarks(to, { ...before, items: before.items.filter((one) => !gone.includes(one)) });
      void sounds.drop(gone.flatMap((one) => one.clip?.id ?? []));
    },
    draftPictures(to) {
      let pictures = attached.get(to);
      if (!pictures) attached.set(to, (pictures = loadPictures(to)));
      return pictures;
    },
    draftFiles(to) {
      let files = enclosed.get(to);
      if (!files) enclosed.set(to, (files = loadFiles(to)));
      return files;
    },
    add(to, files, kinds) {
      if (files.length === 0) return;
      changeAdding(to, { count: addingTo(to).count + files.length, notice: null });
      line = line.then(async () => {
        const problems = new Set<string>();
        for (const file of files) {
          await add(to, file, kinds).catch((error) =>
            problems.add(error instanceof NoPicture || error instanceof NoFile ? error.message : String(error)),
          );
          changeAdding(to, { count: addingTo(to).count - 1 });
        }
        if (problems.size > 0) changeAdding(to, { notice: [...problems].join(" ") });
      });
    },
    adding: addingTo,
    dropPicture(to, pictureId) {
      changeAdding(to, { notice: null });
      changePictures(to, (pictures) => pictures.filter((picture) => picture.id !== pictureId));
      void photos.drop([pictureId]);
    },
    dropFile(to, fileId) {
      changeAdding(to, { notice: null });
      changeFiles(to, (files) => files.filter((file) => file.id !== fileId));
      void papers.drop([fileId]);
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
    pictureOf: (pictureId) => photos.get(pictureId),
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
