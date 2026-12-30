import { shellOf } from "./shell";

/** Files that came out of a session, and what this device can do with them. */

/** More than this makes a phone slow, and nobody reads it there. Copy and Save take all of it. */
export const SHOWN_CHARS = 200_000;

/** Whether a file can be saved here: not in the installed apps, see docs/design/shells.md. */
export const canSave = (): boolean => shellOf(navigator.userAgent) === null;

/** Long enough for a slow phone to begin with it. */
const LET_GO_MS = 60_000;

/** Hands a file to the browser to save, under the name it was sent with. */
export function saveAs(file: Blob, name: string): void {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), LET_GO_MS);
}
