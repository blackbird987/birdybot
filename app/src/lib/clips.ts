/** One recording. Its sound is kept under the same id (kept.ts). */
export interface Clip {
  id: string;
  /** Measured: a recorded file does not always say. */
  seconds: number;
  /** How much of `MAX_BYTES` it takes. */
  bytes: number;
  /** This browser could not store it, so it is gone when the page closes. */
  fleeting?: true;
}

/*
 * What one message can hold. The server has the same limits (VOICE_CLIPS and
 * FORM_BYTES in bot/app_server/web.py), and the bytes leave room for the text.
 */
export const MAX_CLIPS = 10;
/** For the clips, the pictures and the files together. */
export const MAX_BYTES = 24_000_000;
/** For one clip. */
export const MAX_SECONDS = 10 * 60;

export const bytesOf = (parts: readonly { bytes: number }[]): number => parts.reduce((sum, part) => sum + part.bytes, 0);
