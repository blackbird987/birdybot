import { use, useRef, useState } from "react";
import type { BotSettings } from "../../contract";
import { type Login, LoginContext, onlySample } from "./login";
import { newId } from "./outbox";
import { UNKNOWN, whyNotSent } from "./refused";

/** Changing something on the page Settings. The bot answers with how all of it is after that. */
export interface Changing {
  /** What is on its way, by its place on the page. */
  busy: string | null;
  problem: { place: string; text: string } | null;
  /** `send` gets an id for what may be done only once. Whether it was done. */
  ask(place: string, send: (login: Login, id: string) => Promise<BotSettings>): Promise<boolean>;
}

export function useChanging(take: (now: BotSettings) => void): Changing {
  const login = use(LoginContext);
  const [state, setState] = useState<Omit<Changing, "ask">>({ busy: null, problem: null });
  /** One the bot may have taken: the next try is the same tap once more. */
  const unsure = useRef<{ place: string; id: string } | null>(null);
  return {
    ...state,
    async ask(place, send) {
      if (state.busy !== null) return false;
      const id = unsure.current?.place === place ? unsure.current.id : newId();
      unsure.current = null;
      setState({ busy: place, problem: null });
      try {
        take(await (login ? send(login, id) : onlySample()));
        setState({ busy: null, problem: null });
        return true;
      } catch (error) {
        const text = whyNotSent(error);
        if (text === UNKNOWN) unsure.current = { place, id };
        setState({ busy: null, problem: { place, text } });
        return false;
      }
    },
  };
}

export const problemOf = ({ problem }: Changing, place: string): string | null => (problem?.place === place ? problem.text : null);
