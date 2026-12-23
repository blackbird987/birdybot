import { type ReactNode, useState } from "react";
import { GlideScope, PageMotion } from "./components/motion";
import { UnknownRoute } from "./components/page";
import { PageContext, type Pages, PagesContext, usePages, visit } from "./lib/pages";
import { pageAddress, parseRoute, type Route, useAddress } from "./lib/router";
import { HomeScreen } from "./screens/home";
import { RepoScreen } from "./screens/repo";
import { ThreadScreen } from "./screens/thread";

function screenOf(route: Route): ReactNode {
  switch (route.page) {
    case "home":
      return <HomeScreen sample={route.sample} />;
    case "repo":
      return <RepoScreen name={route.name} />;
    case "thread":
      return <ThreadScreen id={route.id} family={route.family} />;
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

export function App() {
  const route = parseRoute(useAddress());
  const [pages] = useState<Pages>(() => new Map());
  const address = pageAddress(route) ?? "unknown";
  return (
    <PagesContext value={pages}>
      <PageMotion key={address}>
        <Page address={address}>{screenOf(route)}</Page>
      </PageMotion>
    </PagesContext>
  );
}
