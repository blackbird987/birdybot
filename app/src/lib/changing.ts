import { use, useRef, useState } from "react";
import type { BotSettings, ErrorCode } from "../../contract";
import { type Login, LoginContext, onlySample } from "./login";
import { newId } from "./outbox";
import { Refused, UNKNOWN, whyNotSent } from "./refused";

/** Changing something about the bot or a project. On the page Settings the bot answers with how all of it is after that. */
export interface Changing<T = BotSettings> {
  /** What is on its way, by its place on the page. */
  busy: string | null;
  problem: { place: string; text: string; code: ErrorCode | null } | null;
  /** `send` gets an id for what may be done only once. Whether it was done. */
  ask(place: string, send: (login: Login, id: string) => Promise<T>): Promise<boolean>;
}

export function useChanging<T = BotSettings>(take: (now: T) => void): Changing<T> {
  const login = use(LoginContext);
  const [state, setState] = useState<Omit<Changing<T>, "ask">>({ busy: null, problem: null });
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
        const code = error instanceof Refused ? error.code : null;
        if (text === UNKNOWN || code === "unavailable") unsure.current = { place, id };
        setState({ busy: null, problem: { place, text, code } });
        return false;
      }
    },
  };
}

export const problemOf = ({ problem }: Pick<Changing, "problem">, place: string): string | null => (problem?.place === place ? problem.text : null);
