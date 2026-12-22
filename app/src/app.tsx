import { type ComponentType, useLayoutEffect } from "react";
import type { HomeResponse } from "../contract";
import { HomeScreen, ThreadScreen, UnknownRoute } from "./components/screen";
import type { ThreadView } from "./lib/data";
import { type Look, parseRoute, useHash } from "./lib/router";
import { ConversationHome } from "./looks/conversation/home";
import { ConversationThread } from "./looks/conversation/thread";
import { DashboardHome } from "./looks/dashboard/home";
import { DashboardThread } from "./looks/dashboard/thread";
import { DenseHome } from "./looks/dense/home";
import { DenseThread } from "./looks/dense/thread";
import { Picker } from "./picker";

interface LookScreens {
  Home: ComponentType<{ home: HomeResponse }>;
  Thread: ComponentType<{ view: ThreadView }>;
  /** Where a thread opens. */
  start: "top" | "end";
}

const SCREENS: Record<Look, LookScreens> = {
  conversation: { Home: ConversationHome, Thread: ConversationThread, start: "end" },
  dashboard: { Home: DashboardHome, Thread: DashboardThread, start: "top" },
  dense: { Home: DenseHome, Thread: DenseThread, start: "end" },
};

export function App({ mainThread, oddThread }: { mainThread: string; oddThread: string }) {
  const hash = useHash();
  const route = parseRoute(hash);
  const look = "look" in route ? route.look : undefined;
  useLayoutEffect(() => {
    // On the root element, so the page behind the content has the look's colour too.
    if (look) document.documentElement.dataset.look = look;
    else delete document.documentElement.dataset.look;
  }, [look]);

  switch (route.page) {
    case "picker":
      return <Picker main={mainThread} odd={oddThread} />;
    case "home": {
      const { Home } = SCREENS[route.look];
      return (
        <HomeScreen key={hash} look={route.look} sample={route.sample}>
          {(home) => <Home home={home} />}
        </HomeScreen>
      );
    }
    case "thread": {
      const { Thread, start } = SCREENS[route.look];
      return (
        <ThreadScreen key={hash} look={route.look} id={route.id} start={start}>
          {(view) => <Thread view={view} />}
        </ThreadScreen>
      );
    }
    case "unknown":
      return <UnknownRoute />;
  }
}
