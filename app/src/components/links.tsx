import { ChevronLeft, ExternalLink } from "lucide-react";
import type { MouseEvent, ReactNode } from "react";
import { usePages, visit } from "../lib/pages";
import { goBack, homeHref, replaceAddress, threadHref } from "../lib/router";
import { cn } from "../lib/utils";
import { GlidingTitle, useGlide } from "./motion";
import { buttonVariants } from "./ui/button";

/** What you cannot do here yet happens in Discord, and the link says so. */
export function DiscordLink({
  href,
  children = "Open in Discord",
  variant = "soft",
  className,
}: {
  href: string;
  children?: ReactNode;
  variant?: "need" | "soft" | "ghost";
  className?: string;
}) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={cn(buttonVariants({ variant }), className)}>
      <span>{children}</span>
      <ExternalLink aria-hidden />
    </a>
  );
}

/** A tap that stays on this page, not one that opens another tab. */
export const isPlainTap = (event: MouseEvent): boolean =>
  event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

/** Back to where you came from. Without that it leads home. */
export function BackLink({ fallback = homeHref() }: { fallback?: string }) {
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

/** For `place`: a tap takes the place of the sheet, so Back does not open it again. */
export const IN_SHEET = "sheet";

/** For a link in a row or a card: a tap anywhere on the nearest `relative` element counts. */
export const WHOLE_ROW =
  "outline-none after:absolute after:inset-0 hover:after:bg-white/3 focus-visible:after:rounded-[inherit] focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 active:after:bg-white/5";

/** The title of a thread, leading to it. `place` tells two rows of one thread apart. */
export function ThreadLink({ to, place }: { to: Heading; place: string }) {
  const { on, href, onClick } = useThreadLink(to, place);
  return (
    <a href={href} onClick={onClick} className={WHOLE_ROW}>
      <GlidingTitle id={to.id} on={on}>
        <span className="line-clamp-2 w-fit max-w-full wrap-anywhere">{to.title}</span>
      </GlidingTitle>
    </a>
  );
}
