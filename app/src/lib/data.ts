import { createContext, use, useCallback, useEffect, useMemo, useState } from "react";
import type { HomeResponse, ThreadRequest, ThreadResponse } from "../../contract";
import type { Sample } from "./router";
import { foldThread, type ViewItem } from "./fold";

/** Everything the screens ask for. `now` is here so sample data can hold it still. */
export interface AppData {
  now(): number;
  home(sample: Sample): Promise<HomeResponse>;
  /** Null when there is no such thread. */
  thread(id: string, request: ThreadRequest): Promise<ThreadResponse | null>;
}

export const DataContext = createContext<AppData | null>(null);

export function useData(): AppData {
  const data = use(DataContext);
  if (!data) throw new Error("DataContext is missing");
  return data;
}

export type Loaded<T> = { state: "loading" } | { state: "failed" } | { state: "ready"; value: T };

export function useHome(sample: Sample): Loaded<HomeResponse> {
  const data = useData();
  const [loaded, setLoaded] = useState<Loaded<HomeResponse>>({ state: "loading" });
  useEffect(() => {
    let stale = false;
    data.home(sample).then(
      (value) => !stale && setLoaded({ state: "ready", value }),
      () => !stale && setLoaded({ state: "failed" }),
    );
    return () => {
      stale = true;
    };
  }, [data, sample]);
  return loaded;
}

export interface ThreadView extends Omit<ThreadResponse, "events"> {
  items: ViewItem[];
  /** Rejects when the page could not be loaded. */
  loadEarlier(): Promise<void>;
}

const PAGE = 100;

/**
 * The newest page of a thread, folded, growing upwards on request. Give the
 * component that uses this the thread id as `key`, so another thread starts
 * from nothing.
 */
export function useThread(id: string): Loaded<ThreadView | null> {
  const data = useData();
  const [loaded, setLoaded] = useState<Loaded<ThreadResponse | null>>({ state: "loading" });
  useEffect(() => {
    let stale = false;
    data.thread(id, { limit: PAGE }).then(
      (value) => !stale && setLoaded({ state: "ready", value }),
      () => !stale && setLoaded({ state: "failed" }),
    );
    return () => {
      stale = true;
    };
  }, [data, id]);

  const page = loaded.state === "ready" ? loaded.value : null;
  const oldest = page?.events[0]?.id;
  const loadEarlier = useCallback(async () => {
    if (oldest === undefined) return;
    const earlier = await data.thread(id, { before: oldest, limit: PAGE });
    if (!earlier) throw new Error("The thread is gone");
    setLoaded((now) =>
      now.state === "ready" && now.value?.thread.id === id
        ? {
            state: "ready",
            value: {
              ...now.value,
              events: [...earlier.events, ...now.value.events],
              has_earlier: earlier.has_earlier,
            },
          }
        : now,
    );
  }, [data, id, oldest]);

  const events = page?.events;
  const items = useMemo(() => foldThread(events ?? []), [events]);
  return useMemo(() => {
    if (loaded.state !== "ready") return loaded;
    return { state: "ready", value: page && { ...page, items, loadEarlier } };
  }, [loaded, page, items, loadEarlier]);
}
