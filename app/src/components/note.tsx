import { ChevronRight } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useData, useHome } from "../lib/data";
import { type Next, nextUp } from "../lib/next";
import { type Note, NoteContext } from "../lib/note";
import { layOverHome } from "../lib/overlay";
import { threadHref } from "../lib/router";
import { useOnItsWay } from "./not-sent";
import { Button, buttonVariants } from "./ui/button";

const STAYS = 6_000;
/** With something to tap that is only here. */
const STAYS_WITH_UNDO = 10_000;
const STAYS_WITH_MORE = 25_000;

/** An answer this old, in seconds, is from before you were on the page of a session. */
const OLD = 15;

interface Shown extends Note {
  next: Next | null;
  /** Found in an old answer, or in none: the next answer has a last say. */
  unsure: boolean;
  /** When Undo is over, by the clock of this device. */
  undoEnds: number | null;
}

/**
 * The note with the next one in the inbox on it. That comes from what this
 * device knows already, so it asks the bot nothing, and it is found once: it
 * must not change under a finger.
 */
function useNoteWithNext() {
  const [note, setNote] = useState<Shown | null>(null);
  const { now } = useData();
  const loaded = useHome();
  const sends = useOnItsWay();
  const done = useRef(new Map<string, number>()).current;
  const home = useMemo(() => (loaded.state === "ready" ? layOverHome(loaded.value, sends) : null), [loaded, sends]);
  const known = useRef(home);
  useLayoutEffect(() => {
    known.current = home;
    setNote((was) => {
      if (!was?.unsure || !home || now() - home.generated_at > OLD) return was;
      return { ...was, next: nextUp(home, done, was.next), unsure: false };
    });
  }, [home, now, done]);
  const show = useCallback(
    (said: Note) => {
      for (const id of said.done ?? []) done.set(id, now());
      const at = known.current;
      setNote({
        ...said,
        next: said.done && at ? nextUp(at, done) : null,
        unsure: said.done !== undefined && (!at || now() - at.generated_at > OLD),
        undoEnds: said.undoFor === undefined ? null : Date.now() + said.undoFor,
      });
    },
    [now, done],
  );
  const undo = useCallback(() => {
    for (const id of note?.done ?? []) done.delete(id);
    note?.undo?.();
    setNote(null);
  }, [note, done]);
  /** You go where the note leads. What can only be undone here stays for as long as it would have. */
  const follow = useCallback(
    () => setNote((was) => (was?.undo ? { text: was.text, undo: was.undo, done: was.done, undoEnds: was.undoEnds, next: null, unsure: false } : null)),
    [],
  );
  return { note, setNote, show, undo, follow };
}

/**
 * Shows notes under the page: `children` gets the bar, to put it there. It
 * takes room of its own: at the end of the page nothing is behind it, and a bar
 * that is at the bottom already moves up (`--note`), so it is never over
 * something you want to tap. `at`: the session you are looking at.
 */
export function NoteScope({ at, children }: { at: string | null; children: (bar: ReactNode) => ReactNode }) {
  const { note, setNote, show: showNote, undo, follow } = useNoteWithNext();
  /** The pointer or the focus is on it. */
  const [held, setHeld] = useState(false);
  const bar = useRef<HTMLDivElement>(null);
  const show = useCallback(
    (said: Note) => {
      setHeld(false);
      showNote(said);
    },
    [showNote],
  );
  const leaveBy = () => {
    // The link goes, and then nothing says that the focus is not on it any more.
    setHeld(false);
    follow();
  };
  const next = note?.next && note.next.id !== at ? note.next : null;
  useEffect(() => {
    if (!note || held) return;
    const stays = note.more?.length ? STAYS_WITH_MORE : note.undo || note.next ? STAYS_WITH_UNDO : STAYS;
    const timer = window.setTimeout(() => setNote(null), stays);
    return () => window.clearTimeout(timer);
  }, [note, held]);
  // You can keep the note open for longer than it can be undone.
  useEffect(() => {
    if (!note || note.undoEnds === null) return;
    const { undo: _, undoEnds, ...rest } = note;
    const timer = window.setTimeout(() => setNote({ ...rest, undoEnds: null }), undoEnds - Date.now());
    return () => window.clearTimeout(timer);
  }, [note]);
  useLayoutEffect(() => {
    document.documentElement.style.setProperty("--note", `${note ? (bar.current?.offsetHeight ?? 0) : 0}px`);
  }, [note, next]);
  const shown = (
    <div
      ref={bar}
      className="sticky bottom-0 z-20 bg-background"
      onPointerEnter={() => setHeld(true)}
      onPointerLeave={() => setHeld(false)}
      onFocus={() => setHeld(true)}
      onBlur={() => setHeld(false)}
    >
      <div
        className={
          note
            ? "ease-content mx-auto flex max-w-2xl flex-wrap items-center gap-x-1 border-t px-3 pt-1.5 pb-[max(0.375rem,env(safe-area-inset-bottom))]"
            : "contents"
        }
      >
        {/* Always there: a screen reader only says what changes in it. */}
        <p role="status" className={note ? "min-w-0 flex-1 ps-2 text-[0.9375rem]" : "sr-only"}>
          {note && <span className="line-clamp-2 wrap-anywhere">{note.text}</span>}
          {note?.more?.length ? (
            <span className="block max-h-32 overflow-y-auto pb-1 text-sm text-medium">
              {note.more.map((line, n) => (
                <span key={n} className="block wrap-anywhere">
                  {line}
                </span>
              ))}
            </span>
          ) : null}
        </p>
        {note?.undo && (
          <Button variant="ghost" onClick={undo}>
            Undo
          </Button>
        )}
        {note?.href !== undefined && (
          <a href={note.href} className={buttonVariants({ variant: "ghost" })} onClick={leaveBy}>
            Open
          </a>
        )}
        {next && (
          <a
            href={threadHref(next.id)}
            className={buttonVariants({ variant: "soft", className: "mb-1 w-full min-w-0 justify-start gap-1.5" })}
            onClick={leaveBy}
          >
            <span className="shrink-0 text-muted-foreground">Next:</span>{" "}
            <span className="min-w-0 flex-1 truncate text-start">{next.title}</span>
            <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
          </a>
        )}
      </div>
    </div>
  );
  return <NoteContext value={show}>{children(shown)}</NoteContext>;
}
