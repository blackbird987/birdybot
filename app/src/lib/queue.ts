import type { InterruptOffer, WaitingMessage } from "../../contract";
import type { ViewItem } from "./fold";
import { tappedName } from "./doing";

/*
 * What waits until a session is done with what it does now. The bot says what
 * that is and what can be done to it.
 */

/**
 * The conversation without them: the log has a message from the moment it was
 * sent, and what waits is shown where it can still be changed.
 */
export function withoutWaiting(items: readonly ViewItem[], waiting: readonly WaitingMessage[]): ViewItem[] {
  const known = new Set(waiting.flatMap((m) => [m.client_id, m.message_id ?? null]).filter((id) => id !== null));
  return items.filter(
    (item) =>
      item.type !== "said" ||
      !((item.clientId !== null && known.has(item.clientId)) || (item.messageId !== null && known.has(item.messageId))),
  );
}

/** What it says, in one line where it has no words of its own. */
export function wordless({ button, attachments }: WaitingMessage): string | null {
  if (button !== null) return `You tapped ${tappedName(button) ?? readable(button)}`;
  return attachments.length === 0 ? "The bot goes on by itself after this" : null;
}

/** Of an action the app has no word for: "review_code" is "Review code". */
function readable(action: string): string {
  const [name = ""] = action.split(":");
  const words = name.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** What interrupting costs, in front of the button that does it. */
export const lossOf = ({ lost }: InterruptOffer): string | null => (lost.length > 0 ? lost.join(" ") : null);
