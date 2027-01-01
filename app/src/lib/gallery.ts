import type { FileInfo, PictureInfo } from "../../contract";
import type { ContentItem } from "./fold";
import { headline } from "./format";
import { Refused } from "./refused";
import type { PicturePlace } from "./router";

/** A picture of a message, before anything of it is loaded. */
export interface Shot extends PicturePlace {
  /** Its file name, or "" when that is not known. */
  name: string;
  /** What it shows, as far as somebody said so. Never empty. */
  says: string;
  /** In pixels. Null for one from before the bot kept its own. */
  size: { width: number; height: number } | null;
}

const NONE: readonly PictureInfo[] = [];

/** What its pictures are asked for by, see `PicturePlace`. */
export const sourceOf = ({ id, old }: ContentItem): PicturePlace["event"] => old ?? id;

const nameAt = (item: ContentItem, at: number): string => {
  switch (item.type) {
    case "said":
      return item.attachments[at] ?? "";
    case "files":
      return item.files[at]?.name ?? "";
    case "card":
      return item.image ?? "";
    default:
      return "";
  }
};

/** What was written about the pictures of a message, and not by asking about them. */
export function captionOf(item: ContentItem): string {
  if (item.type === "files") return headline(item.body);
  return item.type === "card" ? headline(item.title) : "";
}

/** Whether this is a page a session made, and not a file to read or to save. */
export const isPage = ({ open }: FileInfo): boolean => open === "page";

/** The pictures of a message. One of a page belongs to its card, so that message has none. */
export function shotsOf(item: ContentItem): Shot[] {
  return item.type === "files" && item.files.some(isPage) ? [] : shotsIn(item);
}

/** The picture a page came with, for on its card. */
export const pageShot = (item: ContentItem): Shot | null => shotsIn(item)[0] ?? null;

function shotsIn(item: ContentItem): Shot[] {
  const pictures = "pictures" in item ? item.pictures : NONE;
  return pictures.map(({ at, width, height }) => {
    const name = nameAt(item, at);
    // Of several, one caption can be about any of them.
    const says = (pictures.length === 1 && captionOf(item)) || name || "Picture";
    return { event: sourceOf(item), at, name, says, size: width && height ? { width, height } : null };
  });
}

/** `Picture 2 of 3: ` and what it shows. */
export const labelOf = (shots: readonly Shot[], shot: Shot): string => {
  const which = shots.length > 1 ? `Picture ${shots.indexOf(shot) + 1} of ${shots.length}` : "Picture";
  return shot.says === "Picture" ? which : `${which}: ${shot.says}`;
};

export interface NotThere {
  /** Asking again will not help. */
  gone: boolean;
  why: string;
}

/** Why a picture or a file is not there, made to be read. `otherwise`: what to say when the bot says nothing. */
export function whyNotThere(error: unknown, otherwise = "This picture could not be loaded."): NotThere {
  if (error instanceof Refused) {
    const gone = error.status === 404 || error.status === 410;
    if (error.said !== null && (gone || error.status === 503)) return { gone, why: error.said };
  }
  return { gone: false, why: otherwise };
}

/** It came, and it is not something the browser can draw. */
export const UNREADABLE: NotThere = { gone: true, why: "This browser can't show this picture." };
