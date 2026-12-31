import { createContext, use, useCallback, useEffect, useRef } from "react";
import type { About, Delivered } from "./outbox";
import { placeHref } from "./router";
import { useAway } from "./wide";

/** A line about what just happened, that goes away by itself. */
export interface Note {
  text: string;
  /** Where to see it. */
  href?: string;
  /** What more there is to say, one line each. */
  more?: readonly string[];
  /** Takes it back. The note goes when it is used. */
  undo?: () => void;
  /** What was dealt with, when something was: then the note leads on to the next one in the inbox. */
  done?: readonly string[];
  /** For how long that can still be done, in milliseconds from now. */
  undoFor?: number;
}

/** Shows a note in place of the one that is there. */
export const NoteContext = createContext<(note: Note) => void>(() => {});

/** Says where something went, and says so too when it did not arrive after all. `to`: see `Outbox`. */
export function useSentNote(): (to: string, about: About, sent: Promise<Delivered>) => void {
  const show = use(NoteContext);
  return useCallback(
    (to, { title, repo }, sent) => {
      const starts = placeHref(to) === to;
      const say = (thread: string, begins: string, goes: string, done?: readonly string[]) =>
        show({
          text: starts ? `${begins} a session in ${repo}` : `${goes} ${title || "this session"}`,
          href: placeHref(thread),
          ...(done && { done }),
        });
      say(to, "Starting", "Sent to", starts ? [] : [to]);
      void sent.then(({ to: thread, state }) => {
        if (state === "later") say(thread, "Not sent yet, for", "Not sent yet to");
        else if (state !== "sent") say(thread, "Not sent, for", "Not sent to");
        else if (thread !== to) say(thread, "Started", "Sent to", [thread]);
      });
    },
    [show],
  );
}

/** Whether you still look at the page this is used on. */
export function useHere(): () => boolean {
  const here = useRef(false);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);
  return useCallback(() => here.current, []);
}

/**
 * For once something is sent: what works needs nobody to look at it, so away
 * from this page. Nothing happens when you left it already.
 */
export function useLeave(): () => void {
  const here = useHere();
  const away = useAway();
  return useCallback(() => {
    if (here()) away();
  }, [here, away]);
}
