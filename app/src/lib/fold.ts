import { isKnownEvent } from "../../contract";
import type { Actor, Button, CardColor, FileInfo, InboundEvent, KnownEvent, PictureInfo, SendData, ThreadEvent } from "../../contract";
import { tappedName } from "./doing";

/** A button on a message. `choice` ones answer a question the bot asked. */
export interface ButtonView {
  label: string;
  data: string;
  choice: boolean;
  picked: boolean;
}

interface Item {
  /** Stable over updates, for React keys and anchors. */
  key: string;
  id: number;
  ts: number;
}

/** What every sent or typed message has. */
interface MessageItem extends Item {
  body: string;
  /** Its own id when it is from before the log, see `lib/older.ts`. */
  old: string | null;
  /** Of that one, every message it is made of. Empty for what is from the log. */
  pieces: readonly string[];
  instanceId: string | null;
  edited: boolean;
  delivered: boolean;
  /** Discord could not be reached, and does not have it yet. */
  late: boolean;
  /** Type name of what the send raised. */
  sendError: string | null;
  buttons: ButtonView[];
  /** False once the buttons were taken off the message. */
  buttonsOpen: boolean;
}

export interface SaidItem extends MessageItem {
  type: "said";
  messageId: string | null;
  actor: Actor;
  source: string;
  automated: boolean;
  untrusted: boolean;
  unattributed: boolean;
  testWebhook: boolean;
  voice: boolean;
  ref: boolean;
  envSummary: string | null;
  attachments: string[];
  /** Which of those can be seen here. */
  pictures: PictureInfo[];
  /** What was said about parts of an answer, and what about none of them. The body has the words of both. */
  remarks: Omit<NonNullable<InboundEvent["data"]["remarks"]>, "answer"> | null;
  /** What the app called it, when it was sent from there. */
  clientId: string | null;
  /** Taken back while it waited: the session never got it. */
  cancelled: boolean;
}
export interface AnswerItem extends MessageItem {
  type: "answer";
  messageId: string | null;
  status: string | null;
  origin: string | null;
  mode: string | null;
  meta: Record<string, string>;
  resultFile: string | null;
  errorText: string | null;
  fallback: boolean;
  untrusted: boolean;
}
export interface NoteItem extends MessageItem {
  type: "note";
}
export interface CardItem extends MessageItem {
  type: "card";
  title: string;
  fields: [name: string, value: string][];
  color: CardColor;
  footer: string;
  image: string | null;
  pictures: PictureInfo[];
}
export interface FilesItem extends MessageItem {
  type: "files";
  files: FileInfo[];
  /** Which of those can be seen here. */
  pictures: PictureInfo[];
}

/** One run, however many progress events it took. */
export interface RunItem extends Item {
  type: "run";
  state: string;
  text: string;
  instanceId: string | null;
  startedAt: number | null;
  endedAt: number | null;
  /** How often it went quiet. */
  stalls: number;
}
export interface TapItem extends Item {
  type: "tap";
  actor: Actor;
  label: string;
  choice: boolean;
  stale: boolean;
}
/** Where a message was before it was deleted. */
export interface DeletedItem extends Item {
  type: "deleted";
}
export interface GapItem extends Item {
  type: "gap";
  dropped: number;
}
/** Anything else worth one plain line. */
export interface LineItem extends Item {
  type: "line";
  text: string;
}

/** What one check that found nothing new put in the thread, oldest first. */
export interface Check {
  key: string;
  ts: number;
  items: ViewItem[];
}
/** Such checks with nothing in between. */
export interface QuietItem extends Item {
  type: "quiet";
  checks: Check[];
}

export type ContentItem = SaidItem | AnswerItem | NoteItem | CardItem | FilesItem;
export type ViewItem = ContentItem | RunItem | TapItem | DeletedItem | GapItem | LineItem | QuietItem;

export const GAP_TEXT = "Some messages were not recorded";
export const PURGED_TEXT = "Text removed from the log";

const RUN_OVER = new Set(["finished", "asking", "failed", "killed", "steered", "interrupted"]);
export const isRunOver = (state: string): boolean => RUN_OVER.has(state);

const isChoice = (callback: string): boolean => callback.startsWith("choice:");

const toButtons = (rows: Button[][] | undefined): ButtonView[] =>
  (rows ?? [])
    .flat()
    .map(({ label, data }) => ({ label, data, choice: isChoice(data), picked: false }));

/** Something that was said or posted, and not a line about it. */
export const isContent = (item: ViewItem | undefined): item is ContentItem =>
  item !== undefined && "buttons" in item;

/**
 * Turns the events of one thread into what a screen draws, oldest first.
 *
 * Pure, and safe to call again with more events: duplicates and any order are
 * fine. An event about a message that is not loaded is ignored, because its
 * target can be on an earlier page.
 */
export function foldThread(events: readonly ThreadEvent[]): ViewItem[] {
  const ordered = [...new Map(events.map((e) => [e.id, e])).values()].sort((a, b) => a.id - b.id);
  const items = new Map<string, ViewItem>();
  /** Message id to the key of the item it carries. */
  const byMessage = new Map<string, string>();
  /** The messages of an item that are still there. */
  const messagesOf = new Map<string, Set<string>>();
  /** Items that Discord got in several messages, also after some were deleted. */
  const split = new Set<string>();
  const runByInstance = new Map<string, string>();
  /** The instance of an item, by its key. */
  const madeBy = new Map<string, string>();
  /** The instances that found nothing new, to the last one of the same check. */
  const quiet = new Map<string, string>();

  const link = (key: string, messageId: string) => {
    byMessage.set(messageId, key);
    messagesOf.set(key, (messagesOf.get(key) ?? new Set()).add(messageId));
  };
  const add = (item: ViewItem, messageId: string | null, extra: string[] = []) => {
    items.set(item.key, item);
    const ids = new Set([...(messageId ? [messageId] : []), ...extra]);
    if (ids.size > 1) split.add(item.key);
    for (const id of ids) link(item.key, id);
  };
  const target = (messageId: string | null): ViewItem | undefined => {
    const key = messageId === null ? undefined : byMessage.get(messageId);
    return key === undefined ? undefined : items.get(key);
  };
  /** The item a tap or a removed row is about. A question that is not in Discord goes by its choices. */
  const asked = (messageId: string | null, callback: string): ViewItem | undefined =>
    messageId === null && isChoice(callback)
      ? [...items.values()].findLast((i) => isContent(i) && i.buttons.some((b) => b.data.startsWith(callback)))
      : target(messageId);

  for (const event of ordered) {
    const base: Item = { key: `e${event.id}`, id: event.id, ts: event.ts };
    if (event.instance_id !== null) madeBy.set(base.key, event.instance_id);
    if (!isKnownEvent(event)) {
      const text = event.body.trim();
      add({ ...base, type: "line", text: text ? `${event.kind}: ${text}` : event.kind }, event.message_id);
      continue;
    }

    // Its text was taken out by hand, and with it keys the cases below count on.
    // A run and a delete need none of those, and must still have their effect.
    if (event.data.purged && event.kind !== "progress" && event.kind !== "delete") {
      const known = event.message_id !== null && byMessage.has(event.message_id);
      // Or what it said before would stand there as what holds.
      const was = target(event.message_id);
      if (was?.type === "said" && event.kind === "cancelled") was.cancelled = true;
      if (was?.type === "said" && event.kind === "changed") Object.assign(was, { edited: true, voice: false, body: PURGED_TEXT });
      add({ ...base, type: "line", text: PURGED_TEXT }, known ? null : event.message_id);
      continue;
    }
    if (didNotHappen(event)) continue;

    const message = (sent: SendData = {}): Omit<MessageItem, "type"> => ({
      ...base,
      body: event.body,
      old: null,
      pieces: [],
      instanceId: event.instance_id,
      edited: false,
      delivered: sent.late === true || sent.delivered !== false,
      late: sent.late === true,
      sendError: sent.error ?? null,
      buttons: toButtons(sent.buttons),
      buttonsOpen: true,
    });

    switch (event.kind) {
      case "inbound": {
        const d = event.data;
        add(
          {
            ...message(d.late ? { late: true } : {}),
            type: "said",
            messageId: event.message_id,
            actor: event.actor,
            source: event.source,
            automated: d.prompt === true,
            untrusted: d.untrusted === true || event.actor === "peer",
            unattributed: d.unattributed === true,
            testWebhook: d.test_webhook === true,
            voice: d.voice === true,
            ref: d.ref === true,
            envSummary: d.env_summary ?? null,
            attachments: d.attachments ?? [],
            pictures: d.pictures ?? [],
            remarks: d.remarks ?? null,
            clientId: d.client_id ?? null,
            cancelled: false,
          },
          event.message_id,
          d.message_ids,
        );
        break;
      }

      case "result": {
        const d = event.data;
        add(
          {
            ...message(d),
            type: "answer",
            messageId: event.message_id,
            status: d.status ?? null,
            origin: d.origin ?? null,
            mode: d.mode ?? null,
            meta: d.meta ?? {},
            resultFile: d.result_file ?? null,
            errorText: d.error_text ?? null,
            fallback: d.fallback === true,
            untrusted: event.actor === "peer",
          },
          event.message_id,
          d.message_ids,
        );
        break;
      }

      case "message":
        // The tap itself is on the page already.
        if (event.data.repeats === "tap") break;
        add({ ...message(event.data), type: "note" }, event.message_id, event.data.message_ids);
        break;

      case "list":
        add({ ...message(event.data), type: "note" }, event.message_id, event.data.message_ids);
        break;

      case "card": {
        const { title, fields, color, footer, image, pictures = [] } = event.data;
        add(
          { ...message(event.data), type: "card", title, fields, color, footer, image: image ?? null, pictures },
          event.message_id,
          event.data.message_ids,
        );
        break;
      }

      case "file":
        add(
          { ...message(event.data), type: "files", files: event.data.files, pictures: event.data.pictures ?? [] },
          event.message_id,
          event.data.message_ids,
        );
        break;

      case "progress": {
        const { message_id: messageId, instance_id: instanceId, body } = event;
        const { state } = event.data;
        // `started` has no instance id, so the message id joins first.
        const key =
          (messageId === null ? undefined : byMessage.get(messageId)) ??
          (instanceId === null ? undefined : runByInstance.get(instanceId));
        const known = key === undefined ? undefined : items.get(key);
        // Its card was deleted, and a late state must not bring it back.
        if (key !== undefined && !known) break;
        const run: RunItem =
          known?.type === "run"
            ? known
            : {
                ...base,
                type: "run",
                state,
                text: "",
                instanceId,
                startedAt: null,
                endedAt: null,
                stalls: 0,
              };
        if (run !== known) add(run, messageId);
        // Not again after a delete, or the run would outlive its last card.
        else if (messageId !== null && !byMessage.has(messageId)) link(run.key, messageId);
        if (state === "started") run.startedAt = event.ts;
        if (state === "stalled") run.stalls += 1;
        if (isRunOver(state)) run.endedAt = event.ts;
        // `updated` is a rewrite of the card's text, not a new state.
        if (state !== "updated") run.state = state;
        if (body) run.text = body;
        if (instanceId !== null) {
          run.instanceId = instanceId;
          runByInstance.set(instanceId, run.key);
        }
        break;
      }

      case "tap": {
        const { callback, label, values, stale } = event.data;
        const item = asked(event.message_id, callback);
        const button = isContent(item) ? item.buttons.find((b) => b.data === callback) : undefined;
        if (button && !stale) button.picked = true;
        add(
          {
            ...base,
            type: "tap",
            actor: event.actor,
            label: label ?? button?.label ?? values?.join(", ") ?? tappedName(callback) ?? "a button",
            choice: isChoice(callback),
            stale: stale === true,
          },
          null,
        );
        break;
      }

      case "edit": {
        const item = target(event.message_id);
        if (!isContent(item)) break;
        if (event.data.buttons) replaceButtons(item, event.data.buttons);
        if (event.data.text_unchanged) break;
        item.edited = true;
        // The new text is one Discord message. On an answer cut into several
        // it stands for a piece, and must not replace the whole.
        if (!split.has(item.key)) item.body = event.body;
        break;
      }

      // While it waited for its turn. What it said before is nobody's words now.
      case "changed":
      case "cancelled": {
        const { client_id } = event.data;
        const item =
          target(event.message_id) ??
          (client_id ? [...items.values()].find((i) => i.type === "said" && i.clientId === client_id) : undefined);
        if (item?.type !== "said") break;
        if (event.kind === "cancelled") {
          item.cancelled = true;
        } else {
          item.edited = true;
          item.voice = false;
          item.body = event.body;
        }
        break;
      }

      case "buttons_removed": {
        const { prefix } = event.data;
        const item = asked(event.message_id, prefix);
        if (!isContent(item)) break;
        const goes = (b: ButtonView) => b.data.startsWith(prefix);
        // Choices stay readable after the pick, the rest just goes.
        if (item.buttons.some((b) => b.choice && goes(b))) item.buttonsOpen = false;
        item.buttons = item.buttons.filter((b) => b.choice || !goes(b));
        break;
      }

      case "delete": {
        const messageId = event.message_id;
        const item = target(messageId);
        if (!item || messageId === null) break;
        const left = messagesOf.get(item.key);
        left?.delete(messageId);
        // A run stays findable, so that a late state can tell its card is gone.
        if (item.type !== "run") byMessage.delete(messageId);
        if (left?.size) break;
        if (item.type === "run") {
          items.delete(item.key);
        } else if (isContent(item)) {
          items.set(item.key, { type: "deleted", key: item.key, id: item.id, ts: item.ts });
        }
        break;
      }

      // How Discord folds a long answer. The text did not change, and here it
      // is always whole, so only the buttons matter.
      case "expand":
      case "collapse": {
        const item = event.data.in_place ? target(event.message_id) : undefined;
        if (isContent(item) && event.data.buttons) replaceButtons(item, event.data.buttons);
        break;
      }

      case "closed":
        add({ ...base, type: "line", text: "Thread closed" }, null);
        break;

      case "history_loaded": {
        const { count } = event.data;
        const what = count === undefined ? "Older turns" : `${count} older messages`;
        add({ ...base, type: "line", text: `${what} copied in from the session file` }, event.message_id);
        break;
      }

      case "gap":
        add({ ...base, type: "gap", dropped: event.data.dropped }, null);
        break;

      case "removed": {
        const { count } = event.data;
        const what = count === 1 ? "The text of one event was" : `The text of ${count} events was`;
        add({ ...base, type: "line", text: `${what} removed from the log` }, null);
        break;
      }

      // No news: only the messages that show something which was here already.
      case "copied": {
        const item = items.get(`e${event.data.of}`);
        if (!isContent(item)) break;
        item.late = false;
        for (const id of event.data.message_ids ?? []) link(item.key, id);
        if ((messagesOf.get(item.key)?.size ?? 0) > 1) split.add(item.key);
        break;
      }

      case "nothing_new":
        for (const run of event.data.runs) quiet.set(run, event.data.runs[0]!);
        break;
    }
  }
  const checkOf = (item: ViewItem): string | undefined =>
    quiet.get((item.type === "run" ? item.instanceId : null) ?? madeBy.get(item.key) ?? "");
  return foldChecks([...items.values()].filter(hasSomethingToShow), checkOf);
}

/**
 * Puts what each check that found nothing new did in one item, where it began.
 * What a person said meanwhile stays where it is.
 */
function foldChecks(items: readonly ViewItem[], checkOf: (item: ViewItem) => string | undefined): ViewItem[] {
  const checks = new Map<string, Check>();
  const folded: ViewItem[] = [];
  for (const item of items) {
    const name = checkOf(item);
    if (name === undefined) {
      folded.push(item);
      continue;
    }
    // The prompt that started it does not name the run it led to.
    const last = folded.at(-1);
    const prompt = last?.type === "said" && last.automated && last.source === "wake" ? [last] : [];
    if (prompt.length > 0) folded.pop();
    let check = checks.get(name);
    if (!check) {
      check = { key: item.key, ts: item.ts, items: [] };
      checks.set(name, check);
      const before = folded.at(-1);
      if (before?.type === "quiet") before.checks.push(check);
      else folded.push({ type: "quiet", key: `q${item.id}`, id: item.id, ts: item.ts, checks: [check] });
    }
    check.items.push(...prompt, item);
    check.ts = item.ts;
  }
  return folded;
}

/** With what is inside the quiet lines too. */
export const unfolded = (items: readonly ViewItem[]): ViewItem[] =>
  items.flatMap((item) => (item.type === "quiet" ? item.checks.flatMap((check) => check.items) : [item]));

/**
 * Where something is in the list after more came in, or -1. A quiet line can
 * begin further up by then and is another one, so that goes by a check in it.
 */
export function placeOf(was: ViewItem, items: readonly ViewItem[]): number {
  const [first] = unfolded([was]);
  return items.findIndex((item) => unfolded([item]).some(({ key }) => key === first?.key));
}

/** A change that Discord refused: the message, or the thread, is as it was. */
function didNotHappen(event: KnownEvent): boolean {
  switch (event.kind) {
    case "edit":
    case "delete":
    case "buttons_removed":
    case "closed":
      return event.data.delivered === false;
    // `delivered` can be about one of the messages that carry the rest.
    case "expand":
    case "collapse":
      return event.data.unchanged === true;
    default:
      return false;
  }
}

/** New buttons on a message keep the pick that was made on the old ones. */
function replaceButtons(item: ContentItem, rows: Button[][]) {
  const next = toButtons(rows);
  const picked = new Set(item.buttons.filter((b) => b.picked).map((b) => b.data));
  // Only a question is asked once. Merge can be offered again after it failed.
  for (const b of next) b.picked = b.choice && picked.has(b.data);
  const offersChoice = next.some((b) => b.choice);
  const oldChoices = item.buttons.filter((b) => b.choice);
  if (!offersChoice && oldChoices.length > 0) {
    item.buttonsOpen = false;
    next.unshift(...oldChoices);
  }
  item.buttons = next;
}

function hasSomethingToShow(item: ViewItem): boolean {
  return item.type !== "note" || item.body.trim() !== "" || item.buttons.length > 0;
}

/** A question the bot asked that nobody answered yet. */
export function isOpenQuestion(item: ViewItem): boolean {
  // What never arrived cannot be answered.
  if (!isContent(item) || !item.buttonsOpen || !item.delivered) return false;
  const choices = item.buttons.filter((b) => b.choice);
  return choices.length > 0 && !choices.some((b) => b.picked);
}

/** What someone asked, and everything that came of it. */
export interface Turn {
  key: string;
  /** Null for what came before the first question on the page. */
  opener: SaidItem | TapItem | null;
  items: ViewItem[];
  /** The last answer in it. */
  answer: AnswerItem | null;
}

/** Not what was taken back before the session got it: nothing came of that. */
const opensTurn = (item: ViewItem): item is SaidItem | TapItem =>
  (item.type === "said" && !item.cancelled) || (item.type === "tap" && item.choice && !item.stale);

/**
 * Ends the runs that nobody ended. A crash or a hard restart leaves a run
 * without an end in the log, and it would spin for ever. What goes on now is
 * known from `live` alone: that is the last run, and every other one is over.
 */
export function settleRuns(items: readonly ViewItem[], live: { instance_id: string } | null): ViewItem[] {
  const last = items.findLast((item) => item.type === "run");
  // A run that only started has no instance id yet.
  const going = live && last && (last.instanceId ?? live.instance_id) === live.instance_id ? last : null;
  let answer: AnswerItem | null = null;
  return items
    .toReversed()
    .map((item) => {
      if (item.type === "answer") answer = item;
      else if (opensTurn(item)) answer = null;
      if (item.type !== "run") return item;
      const state = !answer ? "interrupted" : answer.status === "failed" ? "failed" : "finished";
      answer = null;
      return item === going || isRunOver(item.state) ? item : { ...item, state };
    })
    .toReversed();
}

/** Splits a thread where someone says something or picks an answer. */
export function groupTurns(items: readonly ViewItem[]): Turn[] {
  const turns: Turn[] = [];
  for (const item of items) {
    const opens = opensTurn(item);
    let turn = turns.at(-1);
    if (opens || !turn) {
      turn = { key: item.key, opener: opens ? item : null, items: [], answer: null };
      turns.push(turn);
      if (opens) continue;
    }
    turn.items.push(item);
    if (item.type === "answer") turn.answer = item;
  }
  return turns;
}
