import { ChevronLeft } from "lucide-react";
import { createContext, type KeyboardEvent, type MouseEvent, use } from "react";
import { usePages, visit } from "../lib/pages";
import { RowPickContext } from "../lib/picking";
import { goBack, homeHref, replaceAddress, threadHref } from "../lib/router";
import { cn } from "../lib/utils";
import { useSidebar } from "../lib/wide";
import { GlidingTitle, useGlide } from "./motion";
import { buttonVariants } from "./ui/button";

/** A tap that stays on this page, not one that opens another tab. */
export const isPlainTap = (event: MouseEvent): boolean =>
  event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

/** The list next to a page leads everywhere, but for a page that is one level under another. */
export const useHasBack = (fallback?: string): boolean => !useSidebar() || fallback !== undefined;

/** Back to where you came from. Without that it leads to the page above this one, `fallback`, or home. */
export function BackLink({ fallback: above }: { fallback?: string | undefined }) {
  const fallback = above ?? homeHref();
  if (!useHasBack(above)) return null;
  return (
    <a
      href={fallback}
      aria-label="Back"
      className={cn(buttonVariants({ variant: "icon" }), "text-foreground")}
      onClick={(event) => {
        if (!isPlainTap(event)) return;
        event.preventDefault();
        goBack(fallback);
      }}
    >
      <ChevronLeft aria-hidden />
    </a>
  );
}

/** What a thread is called and where it lives. */
export interface Heading {
  id: string;
  title: string;
  repo: string;
}

/** What a link to a thread does besides leading there. */
export function useThreadLink(to: Heading, place: string) {
  const { on, start } = useGlide(`${place}:${to.id}`);
  const pages = usePages();
  const href = threadHref(to.id);
  const onClick = (event: MouseEvent) => {
    // So the thread's header is there before its messages are.
    visit(pages, href).heading = to;
    if (place !== IN_SHEET) start();
    else if (isPlainTap(event)) {
      event.preventDefault();
      replaceAddress(href, "forward");
    }
  };
  return { on, href, onClick };
}

/** The session that is open next to a list, to mark its row. */
export const OpenContext = createContext<string | null>(null);

/** For `place`: a tap takes the place of the sheet, so Back does not open it again. */
export const IN_SHEET = "sheet";

/** For a link in a row or a card: a tap anywhere on the nearest `relative` element counts. */
export const WHOLE_ROW =
  "outline-none after:absolute after:inset-0 hover:after:bg-white/3 focus-visible:after:rounded-[inherit] focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 active:after:bg-white/5";

/** And the row of what is open looks like it. */
const OPEN_ROW = "aria-[current=page]:after:bg-white/6 aria-[current=page]:after:shadow-[inset_0.1875rem_0_var(--color-foreground)]";

/**
 * The title of a thread, leading to it. `place` tells two rows of one thread
 * apart. While you pick it is a checkbox, and still a link for another tab.
 */
export function ThreadLink({ to, place }: { to: Heading; place: string }) {
  const { on, href, onClick } = useThreadLink(to, place);
  const open = use(OpenContext) === to.id;
  const pick = use(RowPickContext);
  const picks = pick && {
    role: "checkbox",
    "aria-checked": pick.checked,
    onClick: (event: MouseEvent) => {
      if (!isPlainTap(event)) return;
      event.preventDefault();
      pick.toggle();
    },
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key !== " ") return;
      event.preventDefault();
      if (!event.repeat) pick.toggle();
    },
    // Not behind the bar when the keyboard gets to it.
    className: cn(WHOLE_ROW, "scroll-mb-24"),
  };
  return (
    <a href={href} onClick={onClick} aria-current={open && !pick ? "page" : undefined} className={cn(WHOLE_ROW, OPEN_ROW)} {...picks}>
      <GlidingTitle id={to.id} on={on}>
        <span className="line-clamp-2 w-fit max-w-full wrap-anywhere">{to.title}</span>
      </GlidingTitle>
    </a>
  );
}
