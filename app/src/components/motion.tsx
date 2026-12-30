import { ChevronDown } from "lucide-react";
import {
  addTransitionType, createContext, type ReactNode, startTransition, use, useCallback, useEffect, useMemo, ViewTransition,
} from "react";
import { useKept, usePageMemory } from "../lib/pages";
import { cn } from "../lib/utils";
import { useSidebar } from "../lib/wide";

/*
 * Everything that moves, drawn by the browser from React's <ViewTransition>.
 * The classes are in index.css. A browser that cannot do it switches at once,
 * and so does one that is asked for less motion.
 */

/**
 * A page slides in and out. `lib/router.ts` says in which direction. Next to
 * the list there is no direction: another page takes its place at once.
 */
export function PageMotion({ children }: { children: ReactNode }) {
  const sidebar = useSidebar();
  return (
    <ViewTransition
      default="none"
      enter={sidebar ? "none" : { forward: "page-in", back: "page-in-back", default: "none" }}
      exit={sidebar ? "none" : { forward: "page-out", back: "page-out-back", default: "none" }}
    >
      {children}
    </ViewTransition>
  );
}

const FOLD = "fold";

/**
 * Where a fold opens at once. What moves is drawn over the whole window, so in
 * a list that scrolls by itself it would show outside of that list.
 */
export const StillContext = createContext(false);

/** Draws what `change` changes as a fold that opens or closes. */
export const folding = (change: () => void): void =>
  startTransition(() => {
    addTransitionType(FOLD);
    change();
  });

/** Something that opens in place, and is still open when you come back. */
export function useFold(name: string, initial = false): [open: boolean, toggle: () => void] {
  const [open, setOpen] = useKept(`fold:${name}`, initial);
  const still = use(StillContext);
  const toggle = useCallback(() => {
    if (still) setOpen(!open);
    else folding(() => setOpen(!open));
  }, [open, setOpen, still]);
  return [open, toggle];
}

/**
 * The same, for when `initial` can be another one the next time. How it was
 * first drawn is how it stays, until somebody taps it: the page would be
 * higher or lower than the one you left.
 */
export function useSteadyFold(name: string, initial: boolean): [open: boolean, toggle: () => void] {
  const { kept } = usePageMemory();
  const [open, toggle] = useFold(name, initial);
  useEffect(() => {
    kept.set(`fold:${name}`, open);
  }, [kept, name, open]);
  return [open, toggle];
}

/** On what you tap for it: down while closed, up while open. */
export const FoldArrow = ({ open, className }: { open: boolean; className?: string }) => (
  <ChevronDown aria-hidden className={cn("size-4 shrink-0 text-muted-foreground", open && "rotate-180", className)} />
);

/** What opens. */
export const Unfold = ({ children }: { children: ReactNode }) => (
  <ViewTransition default="none" enter={{ [FOLD]: "fold-in", default: "none" }} exit={{ [FOLD]: "fold-out", default: "none" }}>
    {children}
  </ViewTransition>
);

/** What makes room for it. */
export const Slide = ({ children }: { children: ReactNode }) => (
  <ViewTransition default="none" update={{ [FOLD]: "slide", default: "none" }}>
    {children}
  </ViewTransition>
);

/** The row whose title glides into the page it leads to, and back again. */
const GlideContext = createContext<{ row: string | null; glide: (row: string) => void }>({
  row: null,
  glide: () => {},
});

/**
 * One row per page at most. The browser drops the whole animation when two
 * things on a page have the same name, and one thread can be in two places.
 */
export function GlideScope({ children }: { children: ReactNode }) {
  const [row, glide] = useKept<string | null>("glide", null);
  return <GlideContext value={useMemo(() => ({ row, glide }), [row, glide])}>{children}</GlideContext>;
}

export function useGlide(row: string): { on: boolean; start: () => void } {
  const { row: gliding, glide } = use(GlideContext);
  return { on: gliding === row, start: () => glide(row) };
}

/**
 * A thread's title. `on` in the row that was tapped and in the thread's own
 * header. It moves with the page, so where that stands still it does too.
 */
export function GlidingTitle({ id, on, children }: { id: string; on: boolean; children: ReactNode }) {
  const glides = !useSidebar() && on;
  return (
    <ViewTransition name={glides ? `title-${id}` : undefined} default="none" share={glides ? "glide" : "none"}>
      {children}
    </ViewTransition>
  );
}
