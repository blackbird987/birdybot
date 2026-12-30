import type { FileKind } from "../../contract";
import { bytes } from "./format";

/** One file for a message, sent as it is. What is in it is kept under the same id (kept.ts). */
export interface Attached {
  id: string;
  name: string;
  /** How much of `MAX_BYTES` it takes. */
  bytes: number;
  /** This browser could not store it, so it is gone when the page closes. */
  fleeting?: true;
}

/* The server has the same limit (FILES in bot/app_server/web.py). Which files, and how large, it says itself. */
export const MAX_FILES = 10;
export const FULL = `${MAX_FILES} files is the most for one message. Send these, and add the rest to the next one.`;

/** Why a file was not added. The message is made to be read. */
export class NoFile extends Error {}

const named = ({ name }: File): string => (name === "" ? "That file" : `"${name}"`);
export const unknownKind = (file: File) => new NoFile(`${named(file)} was not added: the bot can't read this kind of file.`);

/** In small letters and with its dot, or empty. An `.env.local` is an `.env` too. */
function endingOf(name: string): string {
  if (/^\.env(\.|$)/i.test(name)) return ".env";
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot).toLowerCase();
}

/** Which of `kinds` it is, going by its name. The bot looks at what is in it. */
export const kindOf = ({ name }: File, kinds: readonly FileKind[]): FileKind | undefined => {
  const ending = endingOf(name);
  return kinds.find((kind) => kind.endings.includes(ending));
};

/** Read while it can be: what a phone picked is not always there for long. Rejects with a `NoFile`. */
export async function take(file: File, kind: FileKind): Promise<Blob> {
  if (file.size > kind.most) {
    throw new NoFile(`${named(file)} is ${bytes(file.size)}, and a ${kind.name} can be ${bytes(kind.most).replace(".0", "")} at most.`);
  }
  if (file.size === 0) throw new NoFile(`${named(file)} is empty, so it was not added.`);
  try {
    return new Blob([await file.arrayBuffer()], { type: file.type });
  } catch {
    throw new NoFile(`${named(file)} can't be read on this device, so it was not added.`);
  }
}
