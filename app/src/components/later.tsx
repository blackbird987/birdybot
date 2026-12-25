import { AlarmClock, X } from "lucide-react";
import { use, useCallback, useId, useRef, useState } from "react";
import { askAgain, useData } from "../lib/data";
import { backAt, laterOptions } from "../lib/later";
import { LoginContext } from "../lib/login";
import { NoteContext } from "../lib/note";
import { newId } from "../lib/outbox";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { cn } from "../lib/utils";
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
export function LaterButton({ session, variant = "icon", className, onDone }: {
  session: PutOff;
  variant?: "icon" | "soft";
  className?: string;
  onDone?: (until: number | null) => void;
}) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  /** What is in the sheet starts anew every time it is opened. */
  const [opened, setOpened] = useState(0);
  const { title, until } = session;
  const now = useData().now();
  if (use(LoginContext) === null) return null;
  const close = () => dialog.current?.close();
  return (
    <>
      <Button
        variant={variant}
        aria-haspopup="dialog"
        aria-label={title ? `Later: ${title}` : "Later"}
        // Over the link that covers a whole row.
        className={cn("relative", variant === "icon" && "[&>svg]:size-5", className)}
        onClick={() => {
          setOpened((n) => n + 1);
          dialog.current?.showModal();
        }}
      >
        <AlarmClock aria-hidden />
        {variant !== "icon" && "Later"}
      </Button>
      <dialog
        ref={dialog}
        aria-labelledby={heading}
        onClick={(event) => {
          // What is in the sheet covers all of it, so this is next to it.
          if (event.target === event.currentTarget) close();
        }}
        className="sheet"
      >
        {opened > 0 && (
          <div className="max-h-[inherit] overflow-y-auto px-3 pt-2 pb-[max(1.25rem,env(safe-area-inset-bottom))] whitespace-normal">
            <div className="flex items-start gap-3 ps-2 pb-2">
              <div className="min-w-0 flex-1 py-2">
                <h2 id={heading} className="text-[1.0625rem] leading-snug font-bold tracking-[-0.02em]">
                  {until === null ? "Later" : `Snoozed, back ${backAt(until, now)}`}
                </h2>
                <p className="line-clamp-2 text-sm text-muted-foreground wrap-anywhere">
                  {title || "This session"}
                </p>
              </div>
              <Button variant="icon" aria-label="Close" onClick={close}>
                <X aria-hidden />
              </Button>
            </div>
            <Choices
              key={opened}
              session={session}
              onDone={(chosen) => {
                close();
                onDone?.(chosen);
              }}
            />
          </div>
        )}
      </dialog>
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
