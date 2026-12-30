import { use, useCallback } from "react";
import type { ToClose } from "../../contract";
import { askAgain, useData } from "../lib/data";
import { LoginContext, onlySample } from "../lib/login";
import { type Note, NoteContext } from "../lib/note";
import { Unsendable, whyNotSent } from "../lib/refused";

/*
 * Closing sessions, one or several. It is one tap for the bot, which closes
 * them everywhere at once and tells Discord a minute later. Until then Undo
 * puts all of them back as they were.
 */

/** One to close. `target` and `confirmed`: see `ToClose` in the contract. */
export interface Closable extends Omit<ToClose, "thread"> {
  id: string;
  title: string;
}

const named = (title: string): string => title || "This session";
const sessions = (n: number): string => (n === 1 ? "1 session" : `${n} sessions`);

/** `tap`: the same for another try. Rejects when none of them was closed. Gives those that were. */
export function useClose(): (those: readonly Closable[], tap: string) => Promise<string[]> {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const { now } = useData();
  return useCallback(
    async (those, tap) => {
      if (!login) return onlySample();
      const asked = those.map(({ id, target, confirmed }) => ({ thread: id, target, ...(confirmed && { confirmed }) }));
      const { closed, stayed, undo_until: until } = await login.close(tap, asked).finally(askAgain);
      const [first] = stayed;
      if (closed.length === 0 && those.length === 1) throw new Unsendable(`${first?.why ?? "It changed in the meantime"}. It is still open.`);
      const more = stayed.map(({ title, why }) => `${named(title)}: ${why.charAt(0).toLowerCase()}${why.slice(1)}`);
      const only = those.length === 1 ? those[0] : undefined;
      const text = only
        ? `${named(only.title)} is closed`
        : [
            closed.length === 0 ? "Nothing was closed" : `${sessions(closed.length)} closed`,
            stayed.length > 0 && `${sessions(stayed.length)} ${stayed.length === 1 ? "stays" : "stay"} open`,
          ].filter(Boolean).join(", ");
      const note: Note = { text, ...(more.length > 0 && { more }) };
      if (until !== null) {
        note.undoFor = Math.max(0, (until - now()) * 1000);
        note.undo = () =>
          void login.undoClose(tap).finally(askAgain).then(
            ({ back }) => show({ text: only ? `${named(only.title)} is open again` : `${sessions(back.length)} open again` }),
            (error: unknown) => show({ text: whyNotSent(error) }),
          );
      }
      show(note);
      return closed;
    },
    [login, show, now],
  );
}
