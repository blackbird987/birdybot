import { type ReactNode, use, useCallback, useEffect, useRef, useState } from "react";
import { GlideScope, PageMotion } from "./components/motion";
import { NoteScope } from "./components/note";
import { useGoOn } from "./components/not-sent";
import { UnknownRoute } from "./components/page";
import { PickBar, PickScope } from "./components/picking";
import { useSearchKeys } from "./components/search-link";
import { Sidebar } from "./components/sidebar";
import { buttonVariants } from "./components/ui/button";
import { HomeContext, useAskHome } from "./lib/data";
import { LoginContext, usePaired } from "./lib/login";
import { emptyPage, PageContext, type Pages, PagesContext, usePages, visit } from "./lib/pages";
import { homeHref, pageAddress, parseRoute, type Route, useAddress } from "./lib/router";
import { useDealtWith } from "./lib/shown";
import { NewVersionContext, useNewVersion } from "./lib/version";
import { SidebarContext, useSidebar, useWide } from "./lib/wide";
import { AccountsScreen } from "./screens/accounts";
import { AddScreen } from "./screens/add";
import { AskScreen, NewScreen } from "./screens/ask";
import { BotSettingsScreen } from "./screens/bot-settings";
import { DevicesScreen } from "./screens/devices";
import { HomeScreen } from "./screens/home";
import { RowScreen } from "./screens/live";
import { NewScheduleScreen } from "./screens/new-schedule";
import { PairScreen } from "./screens/pair";
import { RepoScreen } from "./screens/repo";
import { SearchScreen } from "./screens/search";
import { ShareScreen } from "./screens/share";
import { ThreadScreen } from "./screens/thread";

function screenOf(route: Route): ReactNode {
  switch (route.page) {
    case "home":
      return <HomeScreen sample={route.sample} view={route.view} />;
    case "repo":
      return <RepoScreen name={route.name} tab={route.tab} />;
    case "row":
      return <RowScreen name={route.name} place={route} />;
    case "ask":
      return <AskScreen name={route.name} about={route.about} />;
    case "new":
      return <NewScreen name={route.name} />;
    case "thread":
      return <ThreadScreen id={route.id} at={route.at} family={route.family} picture={route.picture} />;
    case "devices":
      return <DevicesScreen />;
    case "accounts":
      return <AccountsScreen />;
    case "settings":
      return <BotSettingsScreen />;
    case "schedule":
      return <NewScheduleScreen />;
    case "add":
      return <AddScreen />;
    case "search":
      return <SearchScreen project={route.project} />;
    case "share":
      return <ShareScreen again={route.again} />;
    // With sample data there is nothing to connect to.
    case "pair":
    case "unknown":
      return <UnknownRoute />;
  }
}

/** One page with its own memory. Another address is another one of these. */
function Page({ address, children }: { address: string; children: ReactNode }) {
  const pages = usePages();
  const [memory] = useState(() => visit(pages, address));
  return (
    <PageContext value={memory}>
      <GlideScope>
        <div className="min-h-dvh bg-background">{children}</div>
      </GlideScope>
    </PageContext>
  );
}

/**
 * Moves the keyboard to the page when another one came in: to its heading, and
 * while that is still on its way to the page as a whole. Only next to the list,
 * where it would stay in the row that was tapped, and not when something on
 * the page took it already.
 */
function useToPage(address: string) {
  const sidebar = useSidebar();
  const column = useRef<HTMLDivElement>(null);
  const toPage = useCallback(() => {
    const to = column.current?.querySelector<HTMLElement>("h1") ?? column.current;
    if (!to) return;
    to.tabIndex = -1;
    to.focus({ preventScroll: true });
  }, []);
  const shown = useRef(address);
  useEffect(() => {
    if (shown.current === address) return;
    shown.current = address;
    const page = column.current;
    const at = document.activeElement;
    if (!sidebar || !page || (at !== document.body && page.contains(at))) return;
    toPage();
    if (document.activeElement !== page) return;
    const coming = new MutationObserver(() => {
      if (document.activeElement !== page) coming.disconnect();
      else if (page.querySelector("h1")) toPage();
    });
    coming.observe(page, { childList: true, subtree: true });
    return () => coming.disconnect();
  }, [address, sidebar, toPage]);
  return { column, toPage };
}

/** The page, and on a computer the list of sessions next to it. */
function Frame({ route, children }: { route: Route; children: ReactNode }) {
  const sidebar = useSidebar();
  const address = pageAddress(route) ?? "unknown";
  const asks = sidebar || route.page === "home" || route.page === "schedule" || route.page === "search";
  const home = useAskHome(route.page === "home" ? route.sample : "busy", asks);
  useDealtWith(home, sidebar || (route.page === "home" && route.view === "inbox"));
  const { column, toPage } = useToPage(address);
  useSearchKeys(sidebar);
  const list = sidebar && (
    <>
      <a
        href={window.location.hash || homeHref()}
        onClick={(event) => {
          event.preventDefault();
          toPage();
        }}
        className={buttonVariants({
          variant: "primary",
          className: "sr-only focus:not-sr-only focus:fixed focus:start-3 focus:top-3 focus:z-30",
        })}
      >
        Skip to the page
      </a>
      <Sidebar route={route} />
    </>
  );
  return (
    <HomeContext value={home}>
      <NoteScope at={route.page === "thread" ? route.id : null}>
        {(note) => (
          <PickScope>
            <div className={sidebar ? "flex" : undefined}>
              {list}
              <div ref={column} className="min-w-0 flex-1 outline-none">
                <PageMotion key={address}>{children}</PageMotion>
                <PickBar />
                {note}
              </div>
            </div>
          </PickScope>
        )}
      </NoteScope>
    </HomeContext>
  );
}

/** Everything there is to read. What it remembers goes with it when this device is no longer let in. */
function Reader({ route }: { route: Route }) {
  const [pages] = useState<Pages>(() => new Map());
  /** Of what is there on every page. It is never one of the oldest. */
  const [own] = useState(emptyPage);
  useGoOn();
  return (
    <PagesContext value={pages}>
      <PageContext value={own}>
        <SidebarContext value={useWide()}>
          <Frame route={route}>
            <Page address={pageAddress(route) ?? "unknown"}>{screenOf(route)}</Page>
          </Frame>
        </SidebarContext>
      </PageContext>
    </PagesContext>
  );
}

export function App() {
  const { hash, code } = useAddress();
  const login = use(LoginContext);
  const paired = usePaired();
  const route = parseRoute(hash);
  const newer = useNewVersion(login !== null);
  if (login && (!paired || route.page === "pair")) return <PairScreen key={code} code={code} />;
  return (
    <NewVersionContext value={newer}>
      <Reader route={route} />
    </NewVersionContext>
  );
}
