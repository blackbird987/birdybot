/**
 * The thread events, one to one with the `events` table the bot writes
 * (docs/design/event-log.md). These types are the single source: the JSON
 * Schema next to this file is generated from them (`npm run schema`).
 */

/** Who an event is by. `peer` is the other machine. */
export type Actor = "owner" | "guest" | "bot" | "system" | "peer";

/** One button as the bot offered it. `data` is its callback id. */
export interface Button {
  label: string;
  data: string;
}

/** How a message went out. Every key is there only when it applies. */
export interface SendData {
  /** All messages that carry this event, when it took more than one. */
  message_ids?: string[];
  /** Only ever false: a send raised, or came back without an id. */
  delivered?: false;
  /**
   * Discord could not be reached, and gets this later: a `copied` event says when.
   * It is not a failed send, whatever `delivered` says.
   */
  late?: true;
  /** Type name of what a send raised. */
  error?: string;
  silent?: boolean;
  mention?: boolean;
  buttons?: Button[][];
}

/** How a change to something already posted went. Empty when it worked. */
export interface Acted {
  /** Only ever false: Discord refused it, so nothing changed there. */
  delivered?: false;
  /** Type name of what it raised, where that is known. */
  error?: string;
}

export interface Purged {
  /**
   * The text was taken out of the log by hand, because it held a key. The body
   * is empty, and of `data` only what holds the thread together is left: a key
   * these types call required can be missing, so look at this one first.
   */
  purged?: true;
}

interface EventBase<K extends string, D> {
  /**
   * The cursor. One sequence over all threads, so holes between the ids inside
   * one thread are normal. Only a `gap` event means something is missing.
   * @asType integer
   * @minimum 1
   */
  id: number;
  /** Unix time in seconds, with a fraction. */
  ts: number;
  /** Discord ids are strings everywhere, they do not fit a JS number. */
  thread_id: string;
  kind: K;
  actor: Actor;
  /** What started the turn: `user_message`, `wake`, ... Often empty. */
  source: string;
  message_id: string | null;
  instance_id: string | null;
  /** Unformatted markdown. */
  body: string;
  data: D & Purged;
}

/**
 * One of the files of an event that is a picture. The picture itself is at
 * `threads/{id}/events/{event}/pictures/{at}`, for a device that is let in.
 */
export interface PictureInfo {
  /**
   * Its place among the files of the event, from 0.
   * @asType integer
   * @minimum 0
   */
  at: number;
  /** In pixels, upright. Both are missing for one from before the bot kept its own. */
  width?: number;
  height?: number;
}

/** What started a turn. A person's event holds only that person's own words. */
export type InboundEvent = EventBase<
  "inbound",
  {
    /** File names. */
    attachments?: string[];
    /** Which of those are pictures. */
    pictures?: PictureInfo[];
    voice?: boolean;
    /** The message brought a `/ref` block along. */
    ref?: boolean;
    /** The secret door's own account of a `.env` file: names, no values. */
    env_summary?: string;
    /** An armed test webhook passed as the owner. */
    test_webhook?: boolean;
    /** An automated prompt, not a person's words. */
    prompt?: boolean;
    /** Text from another machine. Always labelled as such. */
    untrusted?: boolean;
    /** The bot could not say who this was from. */
    unattributed?: boolean;
    /** It came from the own app: `SayRequest.id`. */
    client_id?: string;
    /** The messages that show it in Discord, when there is more than one or it came from the app. */
    message_ids?: string[];
    /** As in `SendData`. The session got it all the same. */
    late?: true;
    /** The answer before it had a suggested reply. What the owner did with it. */
    suggested?: "as_it_was" | "changed" | "not";
    /**
     * It has remarks on pieces of the answer with event id `answer`. The body has all of the
     * person's words, and here they are apart: `text` is what is about no piece.
     */
    remarks?: { answer: number; text: string; items: { piece: string; text: string; voice?: boolean }[] };
  }
>;

/** A button or menu pick. The body is empty: button words are not the person's. */
export type TapEvent = EventBase<
  "tap",
  { callback: string; label?: string; values?: string[]; stale?: boolean }
>;

/** `quiet`: one message in small print, from a check that found nothing new. */
export type ResultShape = "summary" | "inline" | "preview" | "finalize" | "quiet";

/** An answer, whole. */
export type ResultEvent = EventBase<
  "result",
  SendData & {
    /** `completed`, `failed`, `killed`, ... */
    status?: string | null;
    /** The step that answered: `direct`, `build`, `review_code`, ... */
    origin?: string;
    mode?: string;
    /** File name only. The log has a path on the machine, the server cuts it. */
    result_file?: string | null;
    /** Ready-made strings such as Cost, Duration, Mode, Tokens, Turns, Branch. */
    meta?: Record<string, string>;
    shape?: ResultShape;
    error_text?: string;
    /** A short notice went out in place of the answer. */
    fallback?: boolean;
  }
>;

/** Any other text the bot sent. */
export type MessageEvent = EventBase<
  "message",
  SendData & {
    /** The line only says again, for Discord, what an event of this kind in the same thread says. */
    repeats?: "tap";
  }
>;

export type CardColor = "green" | "gold" | "blurple" | "red";

/** A card. The body is its description. */
export type CardEvent = EventBase<
  "card",
  SendData & {
    title: string;
    fields: [name: string, value: string][];
    color: CardColor;
    footer: string;
    /** File name of the picture on it. */
    image?: string;
    /** That picture. */
    pictures?: PictureInfo[];
  }
>;

export interface FileInfo {
  name: string;
  /** Bytes. */
  size?: number;
  /**
   * There where the app can get it, from `threads/{id}/events/{event}/files/{at}`
   * (`at` counts from 0 in `files`). `text` is one to read in the app, always as
   * plain text. A `page` has its own way in (`PageTicket`). Without it there is only
   * the name.
   */
  open?: "text" | "save" | "page";
  /** Of a page a session made: what stands on its card, in place of the name. */
  title?: string;
}

/** Files the bot shared. The body is the caption. */
export type FileEvent = EventBase<
  "file",
  SendData & {
    files: FileInfo[];
    /** Which of those are pictures. */
    pictures?: PictureInfo[];
  }
>;

/**
 * The run's progress card. `started` has no `instance_id`: join it to the later
 * states by `message_id`. States today: started, stalled, recovered, finished,
 * asking, failed, killed, steered, interrupted, updated. Others are legal. A
 * crash leaves a run without an end, so only `live` says what runs now.
 */
export type ProgressEvent = EventBase<
  "progress",
  SendData & {
    state: string;
    /** The card on Discord still shows the state before. The run did move on. */
    unchanged?: true;
  }
>;

/**
 * With `delivered: false` it did not happen, like for `delete`,
 * `buttons_removed` and `closed`. Older events never say so.
 */
export type EditEvent = EventBase<
  "edit",
  Acted & {
    /** Replaces the buttons, so an empty list is news. */
    buttons?: Button[][];
    /** Only the buttons changed. The body is empty then. */
    text_unchanged?: boolean;
  }
>;

export type DeleteEvent = EventBase<"delete", Acted>;

/**
 * Button rows whose callback starts with `prefix` went away. Without a `message_id`
 * they are the choices of a question that Discord does not have yet.
 */
export type ButtonsRemovedEvent = EventBase<"buttons_removed", Acted & { prefix: string }>;

/** The bot closed the thread. */
export type ClosedEvent = EventBase<"closed", Acted>;

/**
 * `delivered: false` means that some message of it did not arrive. The answer's
 * own message can still have been rewritten, unless `unchanged` is there.
 */
interface FoldData extends SendData {
  /** The first message is the answer's own, rewritten. */
  in_place?: boolean;
  /** Discord refused to rewrite the answer's own message: it is as it was. */
  unchanged?: true;
  /** Messages that went away with it. */
  removed?: string[];
}
export type ExpandEvent = EventBase<"expand", FoldData>;
export type CollapseEvent = EventBase<"collapse", FoldData>;

/** The session list, as posted. */
export type ListEvent = EventBase<"list", SendData>;

/** Old turns copied in from a session file: a pointer and a count, no text. */
export type HistoryLoadedEvent = EventBase<
  "history_loaded",
  SendData & { session_id?: string; count?: number }
>;

/**
 * `dropped` events are missing here. The log has no thread for it, so
 * `thread_id` is empty, and the server puts it on every thread page whose id
 * range it falls in.
 */
export type GapEvent = EventBase<"gap", { dropped: number }>;

/**
 * Discord got event `of` later, because it could not be reached at the time, or
 * it never will. `thread_id` is empty, like for a `gap`, and it is on the pages
 * of the thread it is about. It is no news: `of` had all its words.
 */
export type CopiedEvent = EventBase<
  "copied",
  {
    /**
     * @asType integer
     * @minimum 1
     */
    of: number;
    thread: string;
    /** The messages that show it in Discord. */
    message_ids?: string[];
    /** Why it stays out of Discord. */
    given_up?: string;
  }
>;

/**
 * Someone took the text of `count` older events out of the log. `thread_id` is
 * empty, like for a `gap`. Those events are `purged` now under the ids they
 * always had, so an app that keeps copies drops the ones named here, and all
 * of them when `events` is not there.
 */
export type RemovedEvent = EventBase<
  "removed",
  {
    count: number;
    /** Ids of those events. Left out when there are very many. */
    events?: number[];
    /** Name the key is stored under, never its value. */
    secret?: string;
  }
>;

/**
 * A check, such as a timer that went off, found nothing new. Everything its runs
 * put in the thread is one quiet line, and no list changed for it.
 */
export type NothingNewEvent = EventBase<
  "nothing_new",
  {
    /** The run that ended it, and the tries of it before that. */
    runs: string[];
  }
>;

/** The answer before it suggests a reply: the body. It stands in the message field and not in the conversation. */
export type SuggestedEvent = EventBase<"suggested", { id: string }>;

interface WaitedData {
  client_id?: string;
}
/** Words that waited and were changed before the session got them. The body is what it gets instead. */
export type ChangedEvent = EventBase<"changed", WaitedData>;
/** A message that waited and was taken back, so the session never got it. */
export type CancelledEvent = EventBase<"cancelled", WaitedData>;

/** Every kind this version of the app draws. */
export type KnownEvent =
  | InboundEvent
  | TapEvent
  | ResultEvent
  | MessageEvent
  | CardEvent
  | FileEvent
  | ProgressEvent
  | EditEvent
  | DeleteEvent
  | ButtonsRemovedEvent
  | ClosedEvent
  | ExpandEvent
  | CollapseEvent
  | ListEvent
  | HistoryLoadedEvent
  | GapEvent
  | CopiedEvent
  | RemovedEvent
  | NothingNewEvent
  | SuggestedEvent
  | ChangedEvent
  | CancelledEvent;

export type KnownKind = KnownEvent["kind"];

/**
 * A kind this app does not know yet. Legal, and drawn as a plain line. It also
 * accepts a malformed event of a known kind, so check those against
 * `KnownEvent`.
 */
export type UnknownEvent = EventBase<string, Record<string, unknown>>;

export type ThreadEvent = KnownEvent | UnknownEvent;

/** `satisfies` keeps this list and the union above in step. */
const KNOWN_KINDS = {
  inbound: true,
  tap: true,
  result: true,
  message: true,
  card: true,
  file: true,
  progress: true,
  edit: true,
  delete: true,
  buttons_removed: true,
  closed: true,
  expand: true,
  collapse: true,
  list: true,
  history_loaded: true,
  gap: true,
  copied: true,
  removed: true,
  nothing_new: true,
  suggested: true,
  changed: true,
  cancelled: true,
} satisfies Record<KnownKind, true>;

export const isKnownEvent = (event: ThreadEvent): event is KnownEvent =>
  Object.hasOwn(KNOWN_KINDS, event.kind);
