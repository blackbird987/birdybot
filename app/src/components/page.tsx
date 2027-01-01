import { type ReactNode, useEffect, useLayoutEffect, useState } from "react";
import { askAgain, type Loaded } from "../lib/data";
import { when } from "../lib/format";
import { usePageMemory } from "../lib/pages";
import { AWAY, useAway } from "../lib/reach";
import { useRestarting } from "../lib/restart";
import { homeHref } from "../lib/router";
import { cn } from "../lib/utils";
import { BackLink, useHasBack } from "./links";
import { Button, buttonVariants } from "./ui/button";

/** A screen with only a message on it. */
export function Message({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col items-start justify-center gap-4 p-6">
      <h1 className="text-xl font-bold tracking-[-0.02em]">{title}</h1>
      {children}
    </main>
  );
}

export const HomeLink = () => (
  <a href={homeHref()} className={buttonVariants({ variant: "primary" })}>
    Back to home
  </a>
);

export const UnknownRoute = () => {
  useTitle("Not found");
  return (
    <Message title="There is no page here">
      <HomeLink />
    </Message>
  );
};

/** Only shows when it takes long enough to wonder. */
export const Loading = () => (
  <p role="status" className="late px-5 py-6 text-muted-foreground">
    Loading
  </p>
);

/** As long as it is as it should be that there is no answer. The page asks again by itself. */
const RESTARTING = "The bot is restarting. This comes back by itself.";

function Failed() {
  const restarting = useRestarting();
  const away = useAway();
  if (restarting) {
    return (
      <p role="status" className="px-5 py-6 font-semibold">
        {RESTARTING}
      </p>
    );
  }
  if (away) {
    return (
      <div className="flex flex-col items-start gap-4 px-5 py-6">
        <p role="alert" className="font-semibold">{AWAY[away]}</p>
        <p className="text-medium">This page keeps trying by itself.</p>
        {/* Not by loading the app again: there is nobody to load it from. */}
        <Button variant="primary" onClick={askAgain}>
          Try again
        </Button>
      </div>
    );
  }
  return (
    <div role="alert" className="flex flex-col items-start gap-4 px-5 py-6">
      <p className="font-semibold">This could not be loaded</p>
      <Button variant="primary" onClick={() => window.location.reload()}>
        Try again
      </Button>
    </div>
  );
}

export function Outdated({ className }: { className?: string }) {
  const restarting = useRestarting();
  const away = useAway();
  return (
    <p role="status" className={cn("rounded-[0.875rem] border bg-muted px-4 py-2.5 text-sm text-medium", className)}>
      {restarting ? RESTARTING : `This is from earlier. ${away ? AWAY[away] : "The newest could not be loaded."}`}
    </p>
  );
}

/** One quiet line, for as long as it lasts. The bot only says since when after a minute. */
export function DiscordAway({ since, className }: { since: number | null | undefined; className?: string }) {
  if (since == null) return null;
  return (
    <p role="status" className={cn("rounded-[0.875rem] border bg-muted px-4 py-2.5 text-sm text-medium", className)}>
      {`Discord can\u2019t be reached since ${when(since, Date.now() / 1000)}. Your sessions go on here.`}
    </p>
  );
}

/** Stuck to the bottom of the screen: it comes and goes without moving what you read. */
export const AT_THE_BOTTOM = "sticky bottom-[max(0.75rem,env(safe-area-inset-bottom))] z-10 mx-3 mt-3";

/** What a page shows, or why it does not yet. `footer`: a bar at the bottom of the page says when it is outdated. */
export function Content<T>({ loaded, footer = false, children }: {
  loaded: Loaded<T>;
  footer?: boolean;
  children: (value: T) => ReactNode;
}) {
  // What was still in memory is there at once, only what comes later eases in.
  const [late] = useState(loaded.state === "loading");
  if (loaded.state === "loading") return <Loading />;
  if (loaded.state === "failed") return <Failed />;
  return (
    <div className={late ? "ease-content" : undefined}>
      {children(loaded.value)}
      {loaded.outdated && !footer && <Outdated className={AT_THE_BOTTOM} />}
    </div>
  );
}

/** A page with nothing above it but the way back and what it is called. `ready`: there is something to scroll in. */
export function TitledPage({ title, ready, children }: { title: string; ready: boolean; children: ReactNode }) {
  const back = useHasBack();
  useTitle(title);
  useScroll(ready);
  return (
    <main className="mx-auto max-w-2xl pb-10">
      <header
        className={cn("z-10 flex min-h-16 items-center gap-2 bg-background py-2.5 pe-4 tall:sticky tall:top-0", back ? "ps-1" : "ps-5")}
      >
        <BackLink />
        <h1 className="text-[1.03125rem] font-semibold tracking-[-0.02em]">{title}</h1>
      </header>
      {children}
    </main>
  );
}

export function useTitle(title: string) {
  useEffect(() => {
    document.title = title;
  }, [title]);
}

/**
 * Where a page is scrolled to when it comes in: where you left it, and for a
 * new one the top, or what `start` picks once there is something to see. Two
 * tabs on one page each have a `side` of their own.
 */
export function useScroll(ready: boolean, { start, side = "" }: { start?: () => Element | null; side?: string } = {}) {
  const page = usePageMemory();
  useLayoutEffect(() => {
    if (!ready) {
      window.scrollTo(0, 0);
      return;
    }
    const left = page.scroll.get(side);
    const to = left === undefined ? start?.() : null;
    if (to) to.scrollIntoView();
    else window.scrollTo(0, left ?? 0);
    const save = () => {
      page.scroll.set(side, window.scrollY);
    };
    window.addEventListener("scroll", save, { passive: true });
    return () => window.removeEventListener("scroll", save);
    // `start` is for the first time only.
  }, [ready, page, side]);
}
