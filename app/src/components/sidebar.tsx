import { House } from "lucide-react";
import { useLayoutEffect, useRef } from "react";
import type { HomeResponse } from "../../contract";
import { useHome } from "../lib/data";
import { layOverHome } from "../lib/overlay";
import { usePageMemory } from "../lib/pages";
import { INBOX_LIST, useFrozen } from "../lib/picking";
import { homeHref, type Route } from "../lib/router";
import { emptyInbox, groupSessions, noticesText } from "../lib/sessions";
import { cn } from "../lib/utils";
import { ActiveGroups } from "./entries";
import { OpenContext } from "./links";
import { StillContext } from "./motion";
import { NewSession } from "./new-session";
import { NewVersion } from "./new-version";
import { useOnItsWay, useStuck } from "./not-sent";
import { Content } from "./page";
import { Empty } from "./panel";
import { PickBar } from "./picking";
import { SearchLink } from "./search-link";
import { StatusIcon, waitingStatus } from "./status";

/** The list scrolls by itself, and is where it was when it comes back. */
function useOwnScroll(ready: boolean) {
  const list = useRef<HTMLElement>(null);
  const { scroll } = usePageMemory();
  useLayoutEffect(() => {
    if (ready && list.current) list.current.scrollTop = scroll.get("") ?? 0;
  }, [ready, scroll]);
  const onScroll = () => {
    if (ready && list.current) scroll.set("", list.current.scrollTop);
  };
  return { ref: list, onScroll };
}

function Head({ home, atHome }: { home: HomeResponse | null; atHome: boolean }) {
  const { bot, notices } = home ? groupSessions(home) : { bot: [], notices: [] };
  const apart = [...bot, ...notices];
  const first = apart[0];
  return (
    <div className="sticky top-0 z-10 flex items-center gap-2 bg-background p-3">
      <a
        href={homeHref()}
        aria-current={atHome ? "page" : undefined}
        className="flex min-h-11 min-w-0 flex-1 items-center gap-2.5 rounded-[0.8125rem] px-3 text-[0.9375rem] font-semibold hover:bg-white/5 aria-[current=page]:bg-white/6"
      >
        <House aria-hidden className="size-5 shrink-0 text-muted-foreground" />
        <span className="shrink-0">Home</span>
        {/* What waits there, and is not in this list. */}
        {first && (
          <span className="flex min-w-0 items-center gap-1.5 text-[0.8125rem] font-medium text-medium">
            <StatusIcon status={waitingStatus(first.kind)} hidden className="size-3.5" />
            <span className="truncate">{noticesText(apart)}</span>
          </span>
        )}
      </a>
      <SearchLink project={null} />
      {home && <NewSession repos={home.repos} short />}
    </div>
  );
}

function List({ home: answer }: { home: HomeResponse }) {
  const home = useFrozen(INBOX_LIST, answer);
  const groups = groupSessions(home);
  const empty = emptyInbox(groups, useStuck().length);
  return (
    <>
      {empty && (
        <div className="px-3 pt-3">
          <Empty>{empty}</Empty>
        </div>
      )}
      <ActiveGroups groups={{ ...groups, bot: [], notices: [], outcomes: [] }} />
    </>
  );
}

/**
 * On a computer: the list of sessions, next to every page. It stays where it
 * is while the page next to it changes, with its own scroll and its own folds.
 */
export function Sidebar({ route }: { route: Route }) {
  const loaded = useHome();
  const sends = useOnItsWay();
  const ready = loaded.state === "ready";
  const own = useOwnScroll(ready);
  const now = ready ? { ...loaded, value: layOverHome(loaded.value, sends) } : loaded;
  return (
    <nav
      aria-label="Sessions"
      {...own}
      className={cn(
        "sticky top-0 h-dvh w-[22rem] shrink-0 self-start overflow-x-clip overflow-y-auto overscroll-contain border-e",
        "[scrollbar-width:thin] scroll-pt-20 scroll-pb-6",
      )}
    >
      <StillContext value={true}>
        <OpenContext value={route.page === "thread" ? route.id : null}>
          {/* As high as what is around it, so the bar is at the bottom under a short list too. */}
          <div className="min-h-full pb-6">
            <Head home={now.state === "ready" ? now.value : null} atHome={route.page === "home"} />
            <NewVersion />
            <Content loaded={now}>{(home) => <List home={home} />}</Content>
          </div>
          <PickBar beside />
        </OpenContext>
      </StillContext>
    </nav>
  );
}
