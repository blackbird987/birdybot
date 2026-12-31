import { createContext, type ReactNode } from "react";
import type { Clip } from "./clips";
import { headline } from "./format";

/*
 * Remarks on parts of one answer. A piece is a block of it, or one item of a
 * list. They wait in the draft of the thread (outbox.ts) until all of them go
 * in one message.
 */

/** Where a piece starts in the text of its answer, and its markdown as it stands there. */
export interface Piece {
  from: number;
  text: string;
}

/** Words or a clip, never both. */
export interface Remark {
  id: string;
  piece: Piece;
  text: string;
  clip: Clip | null;
}

/** In the order of the answer. */
export interface Remarks {
  /** The event of the answer. */
  answer: number;
  items: readonly Remark[];
}

/** In one message. The same as `REMARKS` in bot/app_server/web.py. */
export const MAX_REMARKS = 20;
/** What the session gets of a piece, `PIECE_CHARS` there. */
const PIECE_CHARS = 600;
/** What the bot puts after a piece that it cut. */
const GOES_ON = 13;

/** One character more than the session gets, so the bot can say that it goes on. */
export const cutPiece = (text: string): string => [...text].slice(0, PIECE_CHARS + 1).join("");

/** What they count for in the length of a message. */
export const charsOf = (remarks: Remarks | null): number =>
  (remarks?.items ?? []).reduce((sum, { piece, text }) => {
    const length = [...piece.text].length;
    return sum + (length > PIECE_CHARS ? PIECE_CHARS + GOES_ON : length) + [...text].length;
  }, 0);

export const clipsOf = (remarks: Remarks | null): Clip[] => (remarks?.items ?? []).flatMap(({ clip }) => clip ?? []);

export const countOf = (n: number): string => `${n} ${n === 1 ? "remark" : "remarks"}`;

/** A piece in one line, to know which one it is. */
export function nameOf(piece: string): string {
  const inside = piece.replace(/^ {0,3}> ?/gm, "").replace(/^\[!\w+\][ \t]*\n?/, "");
  const line = headline(inside);
  if (line === "") return /^\s*(```|~~~)/.test(inside) ? "Code" : inside.trim().slice(0, 80);
  if (!line.startsWith("|")) return line;
  return line.split("|").map((cell) => cell.trim()).filter(Boolean).join(", ");
}

/** What an answer needs to know when you can make remarks on it. */
export interface Pieces {
  /** Where the piece starts that you are saying something about. */
  marked: number | null;
  /** Every piece is a button now. */
  picking: boolean;
  /** `write`: on a button made for it, so the field is next. */
  tap(piece: Piece, write: boolean): void;
  /** What stands under a piece. */
  under(from: number): ReactNode;
}

/** Null where nothing can be said about a piece. */
export const PiecesContext = createContext<Pieces | null>(null);
