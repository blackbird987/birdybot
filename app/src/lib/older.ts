import type { OlderMessage, PictureInfo } from "../../contract";
import type { AnswerItem, FilesItem, NoteItem, SaidItem, ViewItem } from "./fold";

/*
 * What was said before the bot kept a log. It comes as plain messages: the
 * steps, the buttons and the figures of a run are not in there.
 */

/** The pieces of one long text are posted right after each other. */
const PIECES_SECS = 30;
/** What does not fit in one message leaves at least this much in every piece but the last. */
const FULL_PIECE = 1500;
/** From here on, what the bot wrote right before an answer is what it answers. */
const LONG = 600;
const LONG_LINES = 12;

const isPiece = (before: OlderMessage, next: OlderMessage): boolean =>
  before.from === next.from
  && (next.from === "session" || (next.from === "bot" && before.text.length >= FULL_PIECE))
  && before.pictures.length === 0
  && next.at - before.at <= PIECES_SECS;

interface Whole extends OlderMessage {
  pieces: string[];
}

/** Long texts whole again. The last piece names them: only a page before this one can add to it. */
function join(messages: readonly OlderMessage[]): Whole[] {
  const whole: Whole[] = [];
  let last: OlderMessage | null = null;
  for (const message of messages) {
    const start = whole.at(-1);
    if (start && last && isPiece(last, message)) {
      whole[whole.length - 1] = { ...message, at: start.at, text: `${start.text}\n${message.text}`, pieces: [...start.pieces, message.id] };
    } else whole.push({ ...message, pieces: [message.id] });
    last = message;
  }
  return whole;
}

const isLong = (text: string): boolean => text.length > LONG || text.split("\n").length > LONG_LINES;

/** Oldest first, like the messages. Their number is zero: nothing here is ever news. */
export function olderItems(messages: readonly OlderMessage[]): ViewItem[] {
  const whole = join(messages);
  return whole.flatMap((message, n): ViewItem[] => {
    const { id, at: ts, from, text: body, pictures, pieces } = message;
    const base = {
      key: `old:${id}`, id: 0, ts, body, old: id, pieces, instanceId: null, edited: false, delivered: true, late: false, sendError: null,
      buttons: [], buttonsOpen: false,
    };
    const said = (actor: SaidItem["actor"], automated: boolean): SaidItem => ({
      ...base, type: "said", actor, automated, pictures, source: "", untrusted: false, unattributed: false, testWebhook: false,
      voice: false, ref: false, envSummary: null, attachments: [], remarks: null, clientId: null, messageId: null, cancelled: false,
    });
    const files = (shown: PictureInfo[], about: string): FilesItem => ({
      ...base, key: `${base.key}:files`, type: "files", body: about, files: [], pictures: shown,
    });
    if (from === "owner" || from === "guest") return [said(from, false)];
    if (from === "session") {
      const answer: AnswerItem = {
        ...base, type: "answer", messageId: null, status: null, origin: null, mode: null, meta: {}, resultFile: null, errorText: null,
        fallback: false, untrusted: false,
      };
      return pictures.length > 0 ? [files(pictures, ""), answer] : [answer];
    }
    if (pictures.length > 0) return [files(pictures, body)];
    if (whole[n + 1]?.from === "session" && isLong(body)) return [said("system", true)];
    const note: NoteItem = { ...base, type: "note" };
    return [note];
  });
}
