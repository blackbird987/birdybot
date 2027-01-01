import {
  type FilesItem, isContent, isOpenQuestion, isRunOver, type NoteItem, type RunItem, type SaidItem, type Turn, type ViewItem,
} from "./fold";
import { headline } from "./format";
import { isPage } from "./gallery";

/** How a turn stands: its last run, unless something in it waits on the owner. */
export function turnState(turn: Turn): string {
  if (turn.items.some(asksOwner)) return "waiting";
  if (turn.answer?.status === "failed") return "failed";
  const run = turn.items.findLast((item) => item.type === "run");
  return run?.state ?? (turn.opener && !turn.answer ? "unanswered" : "completed");
}

/** One line of the bot above the first question, like what a session was started about. */
export function loneNote({ opener, items }: Turn): NoteItem | null {
  const [first, ...more] = items;
  return !opener && first?.type === "note" && more.length === 0 ? first : null;
}

export function turnTitle(turn: Turn): string {
  const { opener, items } = turn;
  if (opener?.type === "tap") return `Picked: ${opener.label}`;
  const said = opener && headline(opener.body);
  if (said) return said;
  if (opener) {
    const { length } = opener.pictures;
    return length === 0 ? "A message without text" : length === 1 ? "A picture" : `${length} pictures`;
  }
  const first = items[0];
  if (first?.type === "line") return first.text;
  if (first?.type === "quiet") return "Checked, nothing new";
  return headline(loneNote(turn)?.body ?? "") || "Before the first question";
}

/** What wrote a prompt that no person did, by its source in the log. */
const PROMPTS: Readonly<Record<string, string>> = {
  wake: "Wake-up",
  spawn: "Task from another session",
  spawn_dispatch: "Task from another session",
  parent_reply: "Reply from another session",
  wave_resume: "Results from other sessions",
  join: "Results from other sessions",
  replay: "Sent again by the bot",
  callback_resume: "Next step",
  secret_allow: "A key was allowed",
};

export const promptKind = ({ source, untrusted }: SaidItem): string =>
  // A source is a name from the log, and it can be one that every object has.
  untrusted ? "From the other machine, not trusted" : (Object.hasOwn(PROMPTS, source) && PROMPTS[source]) || "Automated prompt";

/** What a run did, for one panel. */
export interface StepsBlock {
  type: "steps";
  key: string;
  /** The last one, how it ended is how the panel reads. */
  run: RunItem;
  steps: ViewItem[];
  /** Seconds over every run in it. Null while one of them is going. */
  took: number | null;
}
/** `pictures`: what was posted on the way to this answer, to stand with it. */
export type Block = StepsBlock | { type: "item"; key: string; item: ViewItem; pictures: FilesItem[] };

/** Whether this has to stand out, instead of being one step among others. */
export const asksOwner = (item: ViewItem): boolean => isContent(item) && isOpenQuestion(item);

const isStep = (item: ViewItem): boolean => {
  if (item.type === "note" || item.type === "files") return !asksOwner(item) && item.delivered;
  return item.type === "run" || item.type === "line" || (item.type === "tap" && !item.choice);
};
/** Something to look at. It comes in the middle of a run, and is no step of it. */
const isPictures = (item: ViewItem): item is FilesItem =>
  item.type === "files" && (item.pictures.length > 0 || item.files.some(isPage)) && !asksOwner(item);

/**
 * A turn as it is drawn: what happened during a run together, the rest apart.
 * The bot posts pictures just before the answer they belong to, and here they
 * are with it.
 */
export function turnBlocks(items: readonly ViewItem[]): Block[] {
  const blocks: Block[] = [];
  const single = (item: ViewItem, pictures: FilesItem[] = []): Block => ({ type: "item", key: item.key, item, pictures });
  let group: ViewItem[] = [];
  /** What came together until now, and then the answer to it if there is one. */
  const close = (answer?: ViewItem) => {
    const runs = group.filter((item) => item.type === "run");
    const run = runs.at(-1);
    const pictures = group.filter(isPictures);
    const rest = run || answer ? group.filter((item) => !isPictures(item)) : group;
    if (run) {
      const over = runs.every((r) => isRunOver(r.state) && r.startedAt !== null && r.endedAt !== null);
      blocks.push({
        type: "steps",
        key: rest[0]!.key,
        run,
        steps: rest.filter((item) => item !== run),
        took: over ? runs.reduce((sum, r) => sum + r.endedAt! - r.startedAt!, 0) : null,
      });
    } else blocks.push(...rest.map((item) => single(item)));
    if (answer) blocks.push(single(answer, pictures));
    else if (run) blocks.push(...pictures.map((item) => single(item)));
    group = [];
  };
  for (const item of items) {
    if (isPictures(item) || isStep(item)) group.push(item);
    else if (item.type === "answer") close(item);
    else {
      close();
      blocks.push(single(item));
    }
  }
  close();
  return blocks;
}

const QUESTION_MAX = 280;

/**
 * Takes the question off the end of an answer, so it can stand in the card
 * with what there is to pick. Only a last paragraph of one plain line, any
 * other ending stays where it is.
 */
export function splitQuestion(body: string): { before: string; question: string | null } {
  const text = body.trimEnd();
  const start = text.lastIndexOf("\n\n");
  const last = text.slice(start < 0 ? 0 : start + 2);
  const plain = /^[\p{L}\p{N}*"'`(].*\?[*"')]*$/u.test(last) && !/^(\d+[.)]|\*)\s/.test(last);
  // An odd number of fences: this is a line of code.
  const inCode = (text.match(/^\s*(```|~~~)/gm)?.length ?? 0) % 2 === 1;
  if (!plain || inCode || last.length > QUESTION_MAX) return { before: body, question: null };
  return { before: start < 0 ? "" : text.slice(0, start), question: last };
}
