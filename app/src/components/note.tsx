import { type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { type Note, NoteContext } from "../lib/note";
import { Button, buttonVariants } from "./ui/button";

const STAYS = 6_000;

/**
 * Shows notes under the page. The bar takes room of its own: at the end of the
 * page nothing is behind it, and a bar that is at the bottom already moves up
 * (`--note`), so it is never over something you want to tap.
 */
export function NoteScope({ children }: { children: ReactNode }) {
  const [note, setNote] = useState<Note | null>(null);
  /** The pointer or the focus is on it. */
  const [held, setHeld] = useState(false);
  const bar = useRef<HTMLDivElement>(null);
  const show = useCallback((next: Note) => {
    setHeld(false);
    setNote(next);
  }, []);
  useEffect(() => {
    if (!note || held) return;
    const timer = window.setTimeout(() => setNote(null), STAYS);
    return () => window.clearTimeout(timer);
  }, [note, held]);
  useLayoutEffect(() => {
    document.documentElement.style.setProperty("--note", `${note ? (bar.current?.offsetHeight ?? 0) : 0}px`);
  }, [note]);
  return (
    <NoteContext value={show}>
      {children}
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
              ? "ease-content mx-auto flex max-w-2xl items-center gap-1 border-t px-3 pt-1.5 pb-[max(0.375rem,env(safe-area-inset-bottom))]"
              : "contents"
          }
        >
          {/* Always there: a screen reader only says what changes in it. */}
          <p role="status" className={note ? "min-w-0 flex-1 ps-2 text-[0.9375rem]" : "sr-only"}>
            {note && <span className="line-clamp-2 wrap-anywhere">{note.text}</span>}
          </p>
          {note?.undo && (
            <Button
              variant="ghost"
              onClick={() => {
                note.undo?.();
                setNote(null);
              }}
            >
              Undo
            </Button>
          )}
          {note?.href !== undefined && (
            <a href={note.href} className={buttonVariants({ variant: "ghost" })} onClick={() => setNote(null)}>
              Open
            </a>
          )}
        </div>
      </div>
    </NoteContext>
  );
}
