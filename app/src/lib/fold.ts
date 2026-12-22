import { isKnownEvent } from "../../contract";
import type { Actor, Button, CardColor, FileInfo, SendData, ThreadEvent } from "../../contract";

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
  instanceId: string | null;
  edited: boolean;
  delivered: boolean;
  /** Type name of what the send raised. */
  sendError: string | null;
  buttons: ButtonView[];
  /** False once the buttons were taken off the message. */
  buttonsOpen: boolean;
}

export interface SaidItem extends MessageItem {
  type: "said";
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
}
export interface AnswerItem extends MessageItem {
  type: "answer";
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
}
export interface FilesItem extends MessageItem {
  type: "files";
  files: FileInfo[];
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

export type ContentItem = SaidItem | AnswerItem | NoteItem | CardItem | FilesItem;
export type ViewItem = ContentItem | RunItem | TapItem | DeletedItem | GapItem | LineItem;

export const GAP_TEXT = "Some messages were not recorded";

const RUN_OVER = new Set(["finished", "failed", "killed", "interrupted"]);
export const isRunOver = (state: string): boolean => RUN_OVER.has(state);

const isChoice = (callback: string): boolean => callback.startsWith("choice:");

const toButtons = (rows: Button[][] | undefined): ButtonView[] =>
  (rows ?? [])
    .flat()
    .map(({ label, data }) => ({ label, data, choice: isChoice(data), picked: false }));

const isContent = (item: ViewItem | undefined): item is ContentItem =>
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
  const messagesOf = new Map<string, Set<string>>();
  const runByInstance = new Map<string, string>();
  /** Progress cards that were deleted: a late state must not bring one back. */
  const goneRuns = new Set<string>();

  const add = (item: ViewItem, messageId: string | null, extra: string[] = []) => {
    items.set(item.key, item);
    const ids = new Set([...(messageId ? [messageId] : []), ...extra]);
    messagesOf.set(item.key, ids);
    for (const id of ids) byMessage.set(id, item.key);
  };
  const target = (messageId: string | null): ViewItem | undefined => {
    const key = messageId === null ? undefined : byMessage.get(messageId);
    return key === undefined ? undefined : items.get(key);
  };

  for (const event of ordered) {
    const base: Item = { key: `e${event.id}`, id: event.id, ts: event.ts };
    if (!isKnownEvent(event)) {
      const text = event.body.trim();
      add({ ...base, type: "line", text: text ? `${event.kind}: ${text}` : event.kind }, event.message_id);
      continue;
    }

    const message = (sent: SendData = {}): Omit<MessageItem, "type"> => ({
      ...base,
      body: event.body,
      instanceId: event.instance_id,
      edited: false,
      delivered: sent.delivered !== false,
      sendError: sent.error ?? null,
      buttons: toButtons(sent.buttons),
      buttonsOpen: true,
    });

    switch (event.kind) {
      case "inbound": {
        const d = event.data;
        add(
          {
            ...message(),
            type: "said",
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
          },
          event.message_id,
        );
        break;
      }

      case "result": {
        const d = event.data;
        add(
          {
            ...message(d),
            type: "answer",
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
      case "list":
        add({ ...message(event.data), type: "note" }, event.message_id, event.data.message_ids);
        break;

      case "card": {
        const { title, fields, color, footer, image } = event.data;
        add(
          { ...message(event.data), type: "card", title, fields, color, footer, image: image ?? null },
          event.message_id,
          event.data.message_ids,
        );
        break;
      }

      case "file":
        add(
          { ...message(event.data), type: "files", files: event.data.files },
          event.message_id,
          event.data.message_ids,
        );
        break;

      case "progress": {
        const { message_id: messageId, instance_id: instanceId, body } = event;
        const { state } = event.data;
        if (messageId !== null && goneRuns.has(messageId)) break;
        // `started` has no instance id, so the message id joins first.
        const known =
          target(messageId) ??
          items.get((instanceId !== null && runByInstance.get(instanceId)) || "");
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
        const item = target(event.message_id);
        const button = isContent(item) ? item.buttons.find((b) => b.data === callback) : undefined;
        if (button && !stale) button.picked = true;
        add(
          {
            ...base,
            type: "tap",
            actor: event.actor,
            label: label ?? button?.label ?? values?.join(", ") ?? "a button",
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
        if ((messagesOf.get(item.key)?.size ?? 0) <= 1) item.body = event.body;
        break;
      }

      case "buttons_removed": {
        const item = target(event.message_id);
        if (!isContent(item)) break;
        const { prefix } = event.data;
        // Choices stay readable after the pick, the rest just goes.
        item.buttons = item.buttons.filter((b) => b.choice || !b.data.startsWith(prefix));
        if (isChoice(prefix)) item.buttonsOpen = false;
        break;
      }

      case "delete": {
        const messageId = event.message_id;
        const item = target(messageId);
        if (!item || messageId === null) break;
        byMessage.delete(messageId);
        const left = messagesOf.get(item.key);
        left?.delete(messageId);
        if (item.type === "run") {
          items.delete(item.key);
          goneRuns.add(messageId);
        } else if (isContent(item) && !left?.size) {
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
    }
  }
  return [...items.values()].filter(hasSomethingToShow);
}

/** New buttons on a message keep the pick that was made on the old ones. */
function replaceButtons(item: ContentItem, rows: Button[][]) {
  const next = toButtons(rows);
  const picked = new Set(item.buttons.filter((b) => b.picked).map((b) => b.data));
  for (const b of next) b.picked = picked.has(b.data);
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
  if (!isContent(item) || !item.buttonsOpen) return false;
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

/** Splits a thread where someone says something or picks an answer. */
export function groupTurns(items: readonly ViewItem[]): Turn[] {
  const turns: Turn[] = [];
  for (const item of items) {
    const opens = item.type === "said" || (item.type === "tap" && item.choice && !item.stale);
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
