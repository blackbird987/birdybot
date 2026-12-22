import { type ReactNode, useEffect, useLayoutEffect, useState } from "react";
import type { HomeResponse } from "../../contract";
import { type ThreadView, useHome, useThread } from "../lib/data";
import { date } from "../lib/format";
import { homeHref, type Look, PICKER_HREF, type Sample } from "../lib/router";
import { DiscordLink } from "./links";
import { buttonVariants } from "./ui/button";

export function Message({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col items-start justify-center gap-4 p-6">
      <h1 className="text-xl font-semibold">{title}</h1>
      {children}
    </main>
  );
}

const Loading = () => (
  <p role="status" className="p-6 text-muted-foreground">
    Loading
  </p>
);
const Failed = () => (
  <Message title="This could not be loaded">
    <button type="button" className={buttonVariants()} onClick={() => window.location.reload()}>
      Try again
    </button>
  </Message>
);

export const UnknownRoute = () => (
  <Message title="There is no page here">
    <a href={PICKER_HREF} className={buttonVariants()}>
      Choose a look
    </a>
  </Message>
);

export function useTitle(title: string) {
  useEffect(() => {
    document.title = title;
  }, [title]);
}

/** Where each address was scrolled to, so going back lands where you were. */
const scrolled = new Map<string, number>();

function Scrolled({ at, start, children }: { at: string; start: "top" | "end"; children: ReactNode }) {
  useLayoutEffect(() => {
    const end = document.documentElement.scrollHeight;
    window.scrollTo(0, scrolled.get(at) ?? (start === "end" ? end : 0));
    const save = () => scrolled.set(at, window.scrollY);
    window.addEventListener("scroll", save, { passive: true });
    return () => window.removeEventListener("scroll", save);
  }, [at, start]);
  return children;
}

export function HomeScreen({
  look,
  sample,
  children,
}: {
  look: Look;
  sample: Sample;
  children: (home: HomeResponse) => ReactNode;
}) {
  const loaded = useHome(sample);
  useTitle("Home");
  if (loaded.state === "loading") return <Loading />;
  if (loaded.state === "failed") return <Failed />;
  return (
    <Scrolled at={homeHref(look, sample)} start="top">
      {children(loaded.value)}
    </Scrolled>
  );
}

export function ThreadScreen({
  look,
  id,
  start = "top",
  children,
}: {
  look: Look;
  id: string;
  start?: "top" | "end";
  children: (view: ThreadView) => ReactNode;
}) {
  const loaded = useThread(id);
  const view = loaded.state === "ready" ? loaded.value : null;
  useTitle(view?.thread.title ?? "Thread");
  if (loaded.state === "loading") return <Loading />;
  if (loaded.state === "failed") return <Failed />;
  if (!view) {
    return (
      <Message title="This thread does not exist">
        <a href={homeHref(look)} className={buttonVariants()}>
          Back to home
        </a>
      </Message>
    );
  }
  return (
    <Scrolled at={`${look}/${id}`} start={start}>
      {children(view)}
    </Scrolled>
  );
}

/** What is above the first message on the page. */
export function ThreadStart({ view, className }: { view: ThreadView; className?: string }) {
  const [loading, setLoading] = useState<"no" | "yes" | "failed">("no");
  if (view.has_earlier) {
    const load = () => {
      setLoading("yes");
      view.loadEarlier().then(
        () => setLoading("no"),
        () => setLoading("failed"),
      );
    };
    return (
      <div className={className}>
        <button type="button" className={buttonVariants()} disabled={loading === "yes"} onClick={load}>
          Show earlier messages
        </button>
        {loading === "failed" && (
          <p role="alert" className="mt-2 text-sm text-critical-ink">
            They could not be loaded. Try again.
          </p>
        )}
      </div>
    );
  }
  if (view.log_started_at === null) return null;
  return (
    <div className={className}>
      <p className="text-sm text-muted-foreground">
        Recording started on {date(view.log_started_at)}. What was said before that is only in Discord.
      </p>
      <DiscordLink href={view.thread.discord_url} variant="ghost" className="-ms-3">
        Read the start in Discord
      </DiscordLink>
    </div>
  );
}
