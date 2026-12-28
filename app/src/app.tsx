import { type ReactNode, use, useState } from "react";
import { GlideScope, PageMotion } from "./components/motion";
import { NoteScope } from "./components/note";
import { UnknownRoute } from "./components/page";
import { LoginContext, usePaired } from "./lib/login";
import { PageContext, type Pages, PagesContext, usePages, visit } from "./lib/pages";
import { pageAddress, parseRoute, type Route, useAddress } from "./lib/router";
import { NewVersionContext, useNewVersion } from "./lib/version";
import { AskScreen, NewScreen } from "./screens/ask";
import { DevicesScreen } from "./screens/devices";
import { HomeScreen } from "./screens/home";
import { RowScreen } from "./screens/live";
import { PairScreen } from "./screens/pair";
import { RepoScreen } from "./screens/repo";
import { ThreadScreen } from "./screens/thread";

function screenOf(route: Route): ReactNode {
  switch (route.page) {
    case "home":
      return <HomeScreen sample={route.sample} />;
    case "repo":
      return <RepoScreen name={route.name} tab={route.tab} />;
    case "row":
      return <RowScreen name={route.name} place={route} />;
    case "ask":
      return <AskScreen name={route.name} about={route.about} />;
    case "new":
      return <NewScreen name={route.name} />;
    case "thread":
      return <ThreadScreen id={route.id} family={route.family} picture={route.picture} />;
    case "devices":
      return <DevicesScreen />;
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

/** Everything there is to read. What it remembers goes with it when this device is no longer let in. */
function Reader({ route }: { route: Route }) {
  const [pages] = useState<Pages>(() => new Map());
  const address = pageAddress(route) ?? "unknown";
  return (
    <PagesContext value={pages}>
      <NoteScope>
        <PageMotion key={address}>
          <Page address={address}>{screenOf(route)}</Page>
        </PageMotion>
      </NoteScope>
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
