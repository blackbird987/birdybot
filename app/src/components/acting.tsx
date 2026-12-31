import { type ReactNode, type RefObject, useEffect, useId, useRef, useState } from "react";
import type { Question, Words } from "../lib/doing";
import { newId } from "../lib/outbox";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { cn } from "../lib/utils";
import { SheetRow, SheetRows } from "./sheet";
import { Button } from "./ui/button";

/*
 * A tap that has the bot do something: it is sent once, says how far it is,
 * and stays there with the reason when it did not count. What can be done now
 * is what the bot says, never what an old message still offers.
 */

/** One thing you can have done. */
export interface Option<A extends string> {
  action: A;
  /** What the bot offered it for. */
  target: string;
  words: Words;
  icon?: ReactNode;
  /** The answer it is about, when it is not about the whole session. */
  from?: string;
  /** Asked first, in place of what the words say. Null: nothing is asked. */
  confirm?: (Question & { more?: ReactNode }) | null;
  /** For what needs more than a tap: opens that, and nothing is done yet. */
  open?: () => void;
}

/** Does it. `id` is of the tap itself. Rejects when it did not count. */
export type Act<A extends string> = (id: string, option: Option<A>) => Promise<unknown>;

/** What the bot says that can be done now. */
export interface Offer<A extends string> {
  /** Null when it can't be done. `from`: see `Option`. */
  target(action: A, from?: string): string | null;
  /** It is being done already, whoever asked for it. */
  busy(action: A): boolean;
  /** What said so: something else once the bot has answered again. */
  said: unknown;
}

/** One tap, until the page itself says what came of it. */
interface Attempt<A extends string> {
  id: string;
  option: Option<A>;
  /** `unsure`: no answer came, so it can have arrived all the same. */
  state: "sending" | "sent" | "refused" | "unsure";
  problem: string | null;
  /** What the bot said when it took it. Null once it took too long to wait for something else. */
  seen: unknown;
}

export interface Acting<A extends string> {
  offer: Offer<A>;
  attempt: Attempt<A> | null;
  start(option: Option<A>): void;
}

/** After this long it is offered again, when nothing else came of it. */
const PATIENCE = 20_000;

const isSame = <A extends string>(a: Option<A>, b: Option<A>): boolean =>
  a.action === b.action && a.target === b.target && a.from === b.from;

function isOver<A extends string>({ option: { action, target, from }, state, seen }: Attempt<A>, offer: Offer<A>): boolean {
  const offered = offer.target(action, from);
  const busy = offer.busy(action);
  switch (state) {
    case "sending":
      return false;
    case "sent":
      // A run takes a while to end, and until then it is the one that is offered.
      return !busy && (seen === null || (action === "stop" ? offered !== target : offer.said !== seen));
    // It did arrive, or there is nothing left to try again.
    case "unsure":
      return busy || offered !== target;
    // Why not stays to be read, until there is something else to do.
    case "refused":
      return busy || (offered !== null && offered !== target);
  }
}

/** Belongs to what it is about and not to a button: the button can go while it is still being done. */
export function useActing<A extends string>(act: Act<A>, offer: Offer<A>): Acting<A> {
  const [attempt, setAttempt] = useState<Attempt<A> | null>(null);
  const newest = useRef(offer.said);
  useEffect(() => {
    newest.current = offer.said;
  }, [offer.said]);
  const over = attempt !== null && isOver(attempt, offer);
  if (over) setAttempt(null);
  useEffect(() => {
    if (attempt?.state !== "sent" || attempt.seen === null) return;
    const timer = window.setTimeout(() => setAttempt((now) => (now === attempt ? { ...now, seen: null } : now)), PATIENCE);
    return () => window.clearTimeout(timer);
  }, [attempt]);

  const start = (option: Option<A>) => {
    // One the bot may have taken is the same tap once more. One it took is not.
    const again = attempt?.state === "unsure" && isSame(attempt.option, option);
    const id = again ? attempt.id : newId();
    const settle = (state: Attempt<A>["state"], problem: string | null) =>
      setAttempt((now) => (now?.id === id ? { ...now, state, problem, seen: newest.current } : now));
    setAttempt({ id, option, state: "sending", problem: null, seen: null });
    act(id, option).then(
      () => settle("sent", null),
      (error: unknown) => {
        const problem = whyNotSent(error);
        settle(problem === UNKNOWN ? "unsure" : "refused", problem);
      },
    );
  };
  return { offer, attempt: over ? null : attempt, start };
}

export const isGoing = <A extends string>(attempt: Attempt<A> | null): attempt is Attempt<A> =>
  attempt?.state === "sending" || attempt?.state === "sent";

/**
 * The second question before something is lost or goes out. It is about one
 * thing: when something else is offered in the meantime, it is not asked any
 * more. `offered`: a name for everything that can be asked about.
 */
function useConfirm(offered: readonly string[]) {
  const [asked, setAsked] = useState<string | null>(null);
  const goBack = useRef<string | null>(null);
  return {
    asked: asked !== null && offered.includes(asked) ? asked : null,
    ask: setAsked,
    close(back: boolean) {
      goBack.current = back ? asked : null;
      setAsked(null);
    },
    /** On the button that asks: after Cancel that is where you were. */
    opener: (name: string) => (button: HTMLButtonElement | null) => {
      if (!button || goBack.current !== name) return;
      goBack.current = null;
      button.focus();
    },
  };
}

/** `question`: the id of what it asks. */
function Confirm({ question, yes, no = "Cancel", onYes, onCancel }: {
  question: string;
  yes: string;
  no?: string;
  onYes(): void;
  onCancel(): void;
}) {
  const cancel = useRef<HTMLButtonElement>(null);
  // Not on the other one: Enter must not go through on its own.
  useEffect(() => cancel.current?.focus(), []);
  return (
    <div role="group" aria-labelledby={question} className="flex flex-wrap gap-[0.5625rem] *:flex-1 *:whitespace-nowrap">
      <Button variant="primary" onClick={onYes}>
        {yes}
      </Button>
      <Button ref={cancel} onClick={onCancel}>
        {no}
      </Button>
    </div>
  );
}

export const CARD = "rounded-[1.125rem] p-4 outline-none";
export const NEED = "bg-linear-to-b from-need-from to-need-to pt-[0.9375rem] text-need-text";

/** How a tap on one of these stands. */
export const attemptOf = <A extends string>({ attempt }: Acting<A>, options: readonly Option<A>[]): Attempt<A> | null =>
  attempt && options.some((option) => isSame(option, attempt.option)) ? attempt : null;

/**
 * What can be done, as buttons under each other or next to each other. In
 * their place comes the second question, and how far it is.
 */
export function Options<A extends string>({ acting, options, need = false, narrow = false, rows = false, place, className }: {
  acting: Acting<A>;
  options: readonly Option<A>[];
  /** On a card that asks. */
  need?: boolean;
  /** As wide as what they say, for next to text that is the point. */
  narrow?: boolean;
  /** For in a sheet. */
  rows?: boolean;
  /** Where you are after a tap, when these buttons go away as a whole. */
  place?: RefObject<HTMLElement | null>;
  className?: string;
}) {
  const own = useRef<HTMLDivElement>(null);
  const question = useId();
  const nameOf = ({ action, target }: Option<A>) => `${action}:${target}`;
  const confirm = useConfirm(options.map(nameOf));
  const attempt = attemptOf(acting, options);
  const asked = options.find((option) => nameOf(option) === confirm.asked);
  const second = asked && (asked.confirm ?? asked.words.confirm);
  const first = options.find((option) => option.words.first);
  const go = (option: Option<A>) => {
    // What was tapped goes away.
    (place ?? own).current?.focus({ preventScroll: true });
    confirm.close(false);
    acting.start(option);
  };
  const tap = (option: Option<A>) => {
    if (option.open) return option.open();
    const asks = option.confirm === undefined ? option.words.confirm : option.confirm;
    if (asks) confirm.ask(nameOf(option));
    else go(option);
  };
  return (
    <div ref={own} tabIndex={-1} className={cn("flex flex-col gap-3 outline-none", className)}>
      {isGoing(attempt) ? (
        <p role="status" className="text-[0.9375rem]">
          {attempt.state === "sending" ? attempt.option.words.asking : attempt.option.words.going}
        </p>
      ) : asked && second ? (
        <>
          <div id={question} className="space-y-1 text-[0.9375rem] leading-[1.45] wrap-anywhere">
            <p className="font-semibold">{second.title}</p>
            {second.text && <p>{second.text}</p>}
            {asked.confirm?.more}
          </div>
          <Confirm question={question} yes={second.yes} no={second.no} onYes={() => go(asked)} onCancel={() => confirm.close(true)} />
        </>
      ) : rows ? (
        <SheetRows>
          {options.map((option) => (
            <SheetRow
              key={nameOf(option)}
              ref={confirm.opener(nameOf(option))}
              name={option.words.label}
              disabled={false}
              onClick={() => tap(option)}
            />
          ))}
        </SheetRows>
      ) : (
        <div className={cn("flex flex-wrap gap-[0.5625rem] *:min-w-fit", !narrow && "*:flex-1")}>
          {options.map((option) => (
            <Button
              key={nameOf(option)}
              ref={confirm.opener(nameOf(option))}
              variant={need && option === first ? "need" : "soft"}
              onClick={() => tap(option)}
            >
              {option.icon}
              {option.words.label}
            </Button>
          ))}
        </div>
      )}
      <p role="status" className="text-sm empty:hidden">
        {attempt?.problem}
      </p>
    </div>
  );
}
