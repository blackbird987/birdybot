import { AlarmClock } from "lucide-react";
import { use, useCallback, useRef, useState } from "react";
import { askAgain, useData } from "../lib/data";
import { backAt, laterOptions } from "../lib/later";
import { LoginContext } from "../lib/login";
import { NoteContext } from "../lib/note";
import { newId } from "../lib/outbox";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { cn } from "../lib/utils";
import { Sheet, useSheet } from "./sheet";
import { Button } from "./ui/button";

/*
 * Putting a session off: it leaves the inbox and comes back by itself. Sooner
 * when something new happens in it, which is for the bot to notice.
 */

/** A session that can be put off, or is. */
export interface PutOff {
  id: string;
  title: string;
  /** When it comes back, in unix seconds. Null when it is in the inbox. */
  until: number | null;
}

/** Puts it off until then, or back in the inbox with null. Rejects when that did not work. */
function usePutOff(): (session: PutOff, until: number | null, tap?: string) => Promise<void> {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const { now } = useData();
  return useCallback(
    async ({ id, title, until: before }, until, tap = newId()) => {
      if (!login) return;
      const put = async (to: number | null, as: string) => {
        await login.snooze(id, as, to);
        askAgain();
        const name = title || "This session";
        return to === null ? `${name} is back in the inbox` : `${name} comes back ${backAt(to, now())}`;
      };
      const text = await put(until, tap);
      const undo = () =>
        void put(before, newId()).then(
          (undone) => show({ text: undone }),
          (error: unknown) => show({ text: whyNotSent(error) }),
        );
      show({ text, undo });
    },
    [login, show, now],
  );
}

interface Choice {
  name: string;
  until: number | null;
}

function Choices({ session, onDone }: { session: PutOff; onDone(until: number | null): void }) {
  const putOff = usePutOff();
  const now = useData().now();
  const [going, setGoing] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  /** One the bot may have taken: another try has to be the same tap. */
  const unsure = useRef<(Choice & { id: string }) | null>(null);
  const choose = async (choice: Choice) => {
    const tap = unsure.current?.name === choice.name ? unsure.current : { ...choice, id: newId() };
    setGoing(choice.name);
    setProblem(null);
    try {
      await putOff(session, tap.until, tap.id);
      unsure.current = null;
      onDone(tap.until);
    } catch (error) {
      const why = whyNotSent(error);
      unsure.current = why === UNKNOWN ? tap : null;
      setProblem(why);
    } finally {
      setGoing(null);
    }
  };
  const choices: Choice[] = [...(session.until === null ? [] : [{ name: "Back to inbox", until: null }]), ...laterOptions(now)];
  return (
    <>
      <ul className="divided overflow-hidden rounded-[1.125rem] bg-card">
        {choices.map((choice) => (
          <li key={choice.name}>
            <button
              type="button"
              disabled={going !== null}
              onClick={() => void choose(choice)}
              className="flex min-h-14 w-full items-center gap-3 px-4 py-2.5 text-start font-semibold hover:bg-muted disabled:opacity-60"
            >
              <span className="min-w-0 flex-1">{choice.name}</span>
              <span className="text-[0.9375rem] font-normal text-medium tabular-nums">
                {going === choice.name ? "Just a moment" : choice.until === null ? "Now" : backAt(choice.until, now).replace(/^at /, "")}
              </span>
            </button>
          </li>
        ))}
      </ul>
      <p role="status" className="px-2 pt-3 text-[0.9375rem] text-medium empty:hidden">
        {problem}
      </p>
    </>
  );
}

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
  const { title, until } = session;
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
        title={until === null ? "Later" : `Snoozed, back ${backAt(until, now)}`}
        line={title || "This session"}
        close={sheet.close}
      >
        {sheet.opened > 0 && (
          <Choices
            key={sheet.opened}
            session={session}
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
        putOff(session, null)
          .catch((error: unknown) => show({ text: whyNotSent(error) }))
          .finally(() => setGoing(false));
      }}
    >
      Back to inbox
    </Button>
  );
}
