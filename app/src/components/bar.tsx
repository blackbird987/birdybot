import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef } from "react";
import { Outdated } from "./page";

/** Less than this is a browser's own bar that slides, and no keyboard. */
const KEYBOARD = 80;

/**
 * Keeps the bar above the keyboard on an iPhone, where the keyboard lies over
 * the page. Android makes the page smaller instead (index.html asks for that).
 * Without one it is where its class puts it, above a note.
 */
function useAboveKeyboard(bar: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const view = window.visualViewport;
    if (!view) return;
    const place = () => {
      // Zoomed in, the same numbers are about the part you look at.
      const under = view.scale === 1 ? window.innerHeight - view.height - view.offsetTop : 0;
      if (bar.current) bar.current.style.bottom = under > KEYBOARD ? `${Math.round(under)}px` : "";
    };
    place();
    view.addEventListener("resize", place);
    view.addEventListener("scroll", place);
    return () => {
      view.removeEventListener("resize", place);
      view.removeEventListener("scroll", place);
    };
  }, [bar]);
}

/** As high as the text in it, up to what its class allows. */
export function useGrowing(field: RefObject<HTMLTextAreaElement | null>, text: string) {
  useLayoutEffect(() => {
    if (!field.current) return;
    field.current.style.height = "auto";
    field.current.style.height = `${field.current.scrollHeight}px`;
  }, [field, text]);
}

/** A text box in the bar. 16 px at least: under that an iPhone zooms in on it. */
export const FIELD =
  "max-h-[min(40dvh,12rem)] min-h-11 min-w-0 resize-none self-start overflow-y-auto bg-transparent py-2.5 text-base leading-6 outline-none placeholder:text-muted-foreground";

/** What stays at the bottom of a page, for what you write. */
export function Bar({ floating, outdated, above, children }: {
  /** Over the page, right above everything here. */
  floating?: ReactNode;
  outdated: boolean;
  /** On top of the box. */
  above?: ReactNode;
  children: ReactNode;
}) {
  const bar = useRef<HTMLElement>(null);
  useAboveKeyboard(bar);
  return (
    <footer
      ref={bar}
      className="pointer-events-none sticky bottom-[var(--note,0px)] z-10 space-y-2 bg-linear-to-t from-background from-60% px-2.5 pt-6 pb-[max(0.875rem,env(safe-area-inset-bottom))]"
    >
      {floating}
      {outdated && <Outdated />}
      {above && <div className="pointer-events-auto">{above}</div>}
      <div className="pointer-events-auto rounded-3xl bg-muted shadow-[inset_0_1px_0_#ffffff0f] outline-foreground/45 has-[textarea:focus-visible]:outline-1">
        {children}
      </div>
    </footer>
  );
}
