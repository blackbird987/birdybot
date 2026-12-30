import { AlarmClock } from "lucide-react";
import { type ReactNode, use, useCallback, useId, useRef, useState } from "react";
import { askAgain, useData, useHome } from "../lib/data";
import { backAt, backWhen, laterOptions, type Moment, momentOf, ownTime, SHORT_LIST, whenShort } from "../lib/later";
import { LoginContext, onlySample } from "../lib/login";
import { NoteContext } from "../lib/note";
import { newId } from "../lib/outbox";
import { UNKNOWN, Unsendable, whyNotSent } from "../lib/refused";
import { named, sessions, whyStayed } from "../lib/several";
import { cn } from "../lib/utils";
import { Sheet, SheetRow, SheetRows, useSheet } from "./sheet";
import { Button } from "./ui/button";

/*
 * Putting sessions off, one or several: they leave the inbox and come back by
 * themselves. Sooner when something new happens in one, which is for the bot
 * to notice.
 */

/** A session that can be put off, or is: then `until` says when it comes back. */
export interface PutOff extends Moment {
  id: string;
  title: string;
}

/** Puts them off until then, or back in the inbox. Rejects when that worked for none. Gives those it worked for. */
export function usePutOff(): (those: readonly PutOff[], to: Moment, tap?: string) => Promise<string[]> {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const { now } = useData();
  return useCallback(
    async (those, to, tap = newId()) => {
      if (!login) return onlySample();
      const [first] = those;
      const only = those.length === 1 ? first : undefined;
      const send = async (ids: readonly string[], moment: Moment, as: string) => {
        const { put, until, stayed } = await login.putOff(as, ids, moment).finally(askAgain);
        if (put.length === 0) {
          throw new Unsendable(only && stayed[0] ? `${stayed[0].why}, so there is nothing to put off.` : "None of them can be put off now.");
        }
        const [one, many] = until === null ? ["is", "are"] : ["comes", "come"];
        const who = only ? named(only.title) : sessions(put.length);
        const when = until === null ? "in the inbox" : moment.short ? "when your list is short" : backAt(until, now());
        const rest = stayed.length > 0 ? `, ${sessions(stayed.length)} ${stayed.length === 1 ? "stays" : "stay"}` : "";
        return { put, text: `${who} ${put.length === 1 ? one : many} back ${when}${rest}`, more: stayed.map(whyStayed) };
      };
      const { put, text, more } = await send(those.map(({ id }) => id), to, tap);
      // Those that were put off already are never taken together.
      const before: Moment = only ? { until: only.until, short: only.short } : INBOX;
      const undo = () =>
        void send(put, before, newId()).then(
          (undone) => show({ text: undone.text }),
          (error: unknown) => show({ text: whyNotSent(error) }),
        );
      show({ text, ...(more.length > 0 && { more }), ...((to.until !== null || to.short) && { done: put }), undo });
      return put;
    },
    [login, show, now],
  );
}

const INBOX: Moment = { until: null, short: false };

interface Choice extends Moment {
  name: string;
}

/** A time of your own, with the picker of the device itself. */
function OwnTime({ disabled, onPick }: { disabled: boolean; onPick(until: number): void }) {
  const now = useData().now;
  const label = useId();
  const [{ first, min, max }] = useState(() => ownTime(now()));
  const [value, setValue] = useState(first);
  const until = momentOf(value, now());
  return (
    <form
      className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (until !== null) onPick(until);
      }}
    >
      <label htmlFor={label} className="w-full font-semibold">
        A time of your own
      </label>
      <input
        id={label}
        type="datetime-local"
        required
        min={min}
        max={max}
        value={value}
        onChange={(event) => setValue(event.target.value)}
        className="h-11 min-w-0 flex-1 rounded-xl bg-muted px-3 text-base tabular-nums"
      />
      <Button type="submit" disabled={disabled || until === null}>
        Put off
      </Button>
      {until === null && <p className="w-full text-sm text-medium">Pick a time that is still to come, at most 14 days away.</p>}
    </form>
  );
}

/** The ways to put these off. `onDone` gets when they come back, and which. */
export function Choices({ those, onDone }: { those: readonly PutOff[]; onDone(until: number | null, put: string[]): void }) {
  const putOff = usePutOff();
  const now = useData().now();
  const home = useHome();
  const [going, setGoing] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  /** One the bot may have taken: another try has to be the same tap. */
  const unsure = useRef<(Choice & { tap: string }) | null>(null);
  const choose = async (choice: Choice) => {
    const last = unsure.current;
    const same = last?.name === choice.name && (choice.name !== OWN || last.until === choice.until);
    const { tap, ...to } = same ? last : { ...choice, tap: newId() };
    setGoing(choice.name);
    setProblem(null);
    try {
      const put = await putOff(those, { until: to.until, short: to.short }, tap);
      unsure.current = null;
      onDone(to.until, put);
    } catch (error) {
      const why = whyNotSent(error);
      unsure.current = why === UNKNOWN ? { ...to, tap } : null;
      setProblem(why);
    } finally {
      setGoing(null);
    }
  };
  const only = those.length === 1 ? those[0] : undefined;
  // Without this one. On a list that is short already it would be back in a minute.
  const others = home.state === "ready" ? home.value.inbox - (only?.until === null ? 1 : 0) : Infinity;
  const choices: (Choice & { side: ReactNode })[] = [
    ...(only && only.until !== null ? [{ name: "Back to inbox", ...INBOX, side: "Now" }] : []),
    ...laterOptions(now).map((option) => ({ ...option, short: false, side: backAt(option.until, now).replace(/^at /, "") })),
    ...((!only || others > SHORT_LIST) && !only?.short
      ? [{ name: "When my list is short", ...whenShort(now), side: `${SHORT_LIST} or fewer left` }]
      : []),
  ];
  return (
    <>
      <SheetRows>
        {choices.map(({ side, ...choice }) => (
          <SheetRow key={choice.name} name={choice.name} disabled={going !== null} onClick={() => void choose(choice)}>
            {going === choice.name ? "Just a moment" : side}
          </SheetRow>
        ))}
        <li>
          <OwnTime disabled={going !== null} onPick={(until) => void choose({ name: OWN, until, short: false })} />
        </li>
      </SheetRows>
      <p role="status" className="px-2 pt-3 text-[0.9375rem] text-medium empty:hidden">
        {problem}
      </p>
    </>
  );
}

const OWN = "own";

/**
 * Opens the ways to put a session off. Not there where nothing can be sent.
 * `onDone` is for once the bot has done it.
 */
export function LaterButton({ session, className, onDone }: {
  session: PutOff;
  className?: string;
  onDone?: (until: number | null) => void;
}) {
  const sheet = useSheet();
  const { title, until, short } = session;
  const now = useData().now();
  if (use(LoginContext) === null) return null;
  return (
    <>
      <Button
        variant="icon"
        aria-haspopup="dialog"
        aria-label={title ? `Later: ${title}` : "Later"}
        // Over the link that covers a whole row.
        className={cn("relative [&>svg]:size-5", className)}
        onClick={sheet.open}
      >
        <AlarmClock aria-hidden />
      </Button>
      <Sheet
        dialog={sheet.dialog}
        title={until === null ? "Later" : `Snoozed, back ${backWhen({ until, short }, now)}`}
        line={title || "This session"}
        close={sheet.close}
      >
        {sheet.opened > 0 && (
          <Choices
            key={sheet.opened}
            those={[session]}
            onDone={(chosen) => {
              sheet.close();
              onDone?.(chosen);
            }}
          />
        )}
      </Sheet>
    </>
  );
}

/** Straight back, for where you see what is put off. */
export function BackToInbox({ session }: { session: PutOff }) {
  const putOff = usePutOff();
  const show = use(NoteContext);
  const [going, setGoing] = useState(false);
  if (use(LoginContext) === null) return null;
  return (
    <Button
      disabled={going}
      aria-label={`Back to inbox: ${session.title || "this session"}`}
      className="relative px-3 text-sm"
      onClick={() => {
        setGoing(true);
        putOff([session], INBOX)
          .catch((error: unknown) => show({ text: whyNotSent(error) }))
          .finally(() => setGoing(false));
      }}
    >
      Back to inbox
    </Button>
  );
}
