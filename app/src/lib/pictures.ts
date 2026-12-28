/** One picture for a message. What is in it is kept under the same id (kept.ts). */
export interface Picture {
  id: string;
  width: number;
  height: number;
  /** How much of `MAX_BYTES` it takes. */
  bytes: number;
  /** This browser could not store it, so it is gone when the page closes. */
  fleeting?: true;
}

/** A picture as it is sent. */
export type Prepared = Pick<Picture, "width" | "height"> & { data: Blob };

/* The server has the same limits (PICTURES and PICTURE_BYTES in bot/app_server/web.py). */
export const MAX_PICTURES = 10;
export const FULL = `${MAX_PICTURES} pictures is the most for one message. Send these, and add the rest to the next one.`;
export const MAX_PICTURE_BYTES = 8_000_000;
/** The long side. Small text in a screenshot can still be read. */
export const MAX_SIDE = 2560;
/** From here on a drawing or a screenshot goes as a photo does. */
const PNG_BYTES = 3_000_000;
const QUALITIES = [0.9, 0.75, 0.5];

/** Why a picture was not added. The message is made to be read. */
export class NoPicture extends Error {}

/** A phone does not always know what a file is, and then opening it tells. */
export const canBePicture = ({ type }: Blob): boolean => type === "" || type.startsWith("image/");

const named = (file: Blob): string => (file instanceof File && file.name !== "" ? `"${file.name}"` : "that picture");
const cannotOpen = (file: Blob) => new NoPicture(`This browser can't open ${named(file)}, so it was not added. Send it as a JPEG or PNG.`);

/** By how it starts: a phone names some files after something else. */
async function startOf(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  return String.fromCharCode(...bytes);
}
const isGif = (start: string) => /^GIF8[79]a/.test(start);
/** Lines and text, which a JPEG makes unsharp. */
const isDrawn = (start: string) => start.startsWith("\x89PNG") || start.startsWith("BM") || start.slice(8) === "WEBP";

/** The width and height as it is looked at: a browser turns a photo the way the camera was held. */
async function opened(file: Blob): Promise<HTMLImageElement> {
  const url = URL.createObjectURL(file);
  try {
    return await new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => (image.naturalWidth > 0 && image.naturalHeight > 0 ? resolve(image) : reject(cannotOpen(file)));
      image.onerror = () => reject(cannotOpen(file));
      image.src = url;
    });
  } finally {
    // The image has what it needs by now.
    URL.revokeObjectURL(url);
  }
}

const saved = (canvas: HTMLCanvasElement, kind: string, quality?: number) =>
  new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, kind, quality));

/**
 * What is sent of a file that was picked: drawn again, so it is no larger than
 * needed, of a kind the bot takes, and without what a camera writes in it, like
 * the place it was taken. Only a GIF goes as it is, or it would stand still.
 * Rejects with a `NoPicture`.
 */
export async function prepare(file: Blob): Promise<Prepared> {
  try {
    const start = await startOf(file);
    const image = await opened(file);
    const { naturalWidth, naturalHeight } = image;
    if (isGif(start)) {
      if (file.size > MAX_PICTURE_BYTES) throw new NoPicture(`${named(file)} is too large. A GIF can be 8 MB at most.`);
      return { data: new Blob([file], { type: "image/gif" }), width: naturalWidth, height: naturalHeight };
    }
    const scale = Math.min(1, MAX_SIDE / Math.max(naturalWidth, naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(naturalHeight * scale));
    const paper = canvas.getContext("2d");
    if (!paper) throw cannotOpen(file);
    paper.imageSmoothingQuality = "high";
    paper.drawImage(image, 0, 0, canvas.width, canvas.height);
    const { width, height } = canvas;
    if (isDrawn(start)) {
      const data = await saved(canvas, "image/png");
      if (data && data.size <= PNG_BYTES) return { data, width, height };
    }
    // What you could look through gets white behind it, and not the black of a JPEG.
    paper.globalCompositeOperation = "destination-over";
    paper.fillStyle = "#fff";
    paper.fillRect(0, 0, width, height);
    for (const quality of QUALITIES) {
      const data = await saved(canvas, "image/jpeg", quality);
      if (data && data.size <= MAX_PICTURE_BYTES) return { data, width, height };
    }
    throw cannotOpen(file);
  } catch (error) {
    throw error instanceof NoPicture ? error : cannotOpen(file);
  }
}
