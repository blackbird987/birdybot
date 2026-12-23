import { createContext, use, useCallback, useEffect, useMemo, useState } from "react";
import type {
  ArchivePage, FamilyPage, FamilyRequest, HomeResponse, RepoResponse, ThreadRequest, ThreadResponse,
} from "../../contract";
import { foldThread, type ViewItem } from "./fold";
import { useKept, usePageMemory } from "./pages";
import type { Sample } from "./router";

/** Everything the screens ask for. `now` is here so sample data can hold it still. */
export interface AppData {
  now(): number;
  home(sample: Sample): Promise<HomeResponse>;
  /** Null when there is no such project. */
  repo(name: string): Promise<RepoResponse | null>;
  /** The archive after `cursor`. Null when there is no such project. */
  archive(name: string, cursor: string): Promise<ArchivePage | null>;
  /** The members of a family that are done. Null when it is no family's parent. */
  family(parentId: string, request: FamilyRequest): Promise<FamilyPage | null>;
  /** Null when there is no such thread. */
  thread(id: string, request: ThreadRequest): Promise<ThreadResponse | null>;
}

export const DataContext = createContext<AppData | null>(null);

export function useData(): AppData {
  const data = use(DataContext);
  if (!data) throw new Error("DataContext is missing");
  return data;
}

export type Loaded<T> =
  | { state: "loading" }
  | { state: "failed" }
  /** `outdated`: this is what we had, asking again did not work. */
  | { state: "ready"; value: T; outdated: boolean };

const takeFresh = <T>(_: T, fresh: T): T => fresh;

/**
 * Loads what a page shows. A page that was here before starts with what it had
 * and asks again behind it. `load` and `merge` have to stay the same functions
 * for the same page, a new one asks again. Also gives a way to change the
 * answer that is there.
 */
function usePage<T>(
  load: () => Promise<T>,
  merge: (old: T, fresh: T) => T = takeFresh,
): [Loaded<T>, (change: (value: T) => T) => void] {
  const page = usePageMemory();
  const [loaded, setLoaded] = useState<Loaded<T>>(() =>
    page.answer ? { state: "ready", value: page.answer.value as T, outdated: false } : { state: "loading" },
  );
  useEffect(() => {
    if (loaded.state === "ready") page.answer = { value: loaded.value };
  }, [page, loaded]);

  useEffect(() => {
    let stale = false;
    load().then(
      (fresh) =>
        !stale &&
        setLoaded((now) => ({
          state: "ready",
          value: now.state === "ready" ? merge(now.value, fresh) : fresh,
          outdated: false,
        })),
      () => !stale && setLoaded((now) => (now.state === "ready" ? { ...now, outdated: true } : { state: "failed" })),
    );
    return () => {
      stale = true;
    };
  }, [load, merge]);

  const change = useCallback((next: (value: T) => T) => {
    setLoaded((now) => (now.state === "ready" ? { ...now, value: next(now.value) } : now));
  }, []);
  return [loaded, change];
}

export function useHome(sample: Sample): Loaded<HomeResponse> {
  const data = useData();
  return usePage(useCallback(() => data.home(sample), [data, sample]))[0];
}

export function useRepo(name: string): Loaded<RepoResponse | null> {
  const data = useData();
  return usePage(useCallback(() => data.repo(name), [data, name]))[0];
}

export interface ThreadView extends Omit<ThreadResponse, "events"> {
  items: ViewItem[];
  /** Rejects when the page could not be loaded. */
  loadEarlier(): Promise<void>;
}

const PAGE = 100;

/**
 * The newest page of a thread on top of what was already there. The earlier
 * pages stay only when the two touch: a gap between them would not show.
 */
export function mergeNewest(old: ThreadResponse | null, fresh: ThreadResponse | null): ThreadResponse | null {
  const first = fresh?.events[0]?.id;
  if (!old || !fresh?.has_earlier || first === undefined) return fresh;
  const at = old.events.findIndex((e) => e.id === first);
  if (at < 0) return fresh;
  return { ...fresh, events: [...old.events.slice(0, at), ...fresh.events], has_earlier: old.has_earlier };
}

/** The newest page of a thread, folded, growing upwards on request. */
export function useThread(id: string): Loaded<ThreadView | null> {
  const data = useData();
  const load = useCallback(() => data.thread(id, { limit: PAGE }), [data, id]);
  const [loaded, change] = usePage(load, mergeNewest);

  const page = loaded.state === "ready" ? loaded.value : null;
  const oldest = page?.events[0]?.id;
  const loadEarlier = useCallback(async () => {
    if (oldest === undefined) return;
    const earlier = await data.thread(id, { before: oldest, limit: PAGE });
    if (!earlier) throw new Error("The thread is gone");
    change((now) =>
      // Not when something else came in between.
      now?.events[0]?.id === oldest
        ? { ...now, events: [...earlier.events, ...now.events], has_earlier: earlier.has_earlier }
        : now,
    );
  }, [data, id, oldest, change]);

  const events = page?.events;
  const items = useMemo(() => foldThread(events ?? []), [events]);
  return useMemo(() => {
    if (loaded.state !== "ready") return loaded;
    return { ...loaded, value: page && { ...page, items, loadEarlier } };
  }, [loaded, page, items, loadEarlier]);
}

/** A list that comes in pages. */
export interface Page<T> {
  items: readonly T[];
  cursor: string | null;
}
export interface Paged<T> {
  items: T[];
  /** Whether there can be more than what is here. */
  more: boolean;
  state: "idle" | "loading" | "failed";
  loadMore(): void;
}

/**
 * The first page, when the answer brought it along, and the older ones on
 * request. What was loaded stays with the page it is on, under `name`.
 */
export function usePaged<T>(
  name: string,
  first: Page<T> | null,
  load: (cursor: string | null) => Promise<Page<T> | null>,
  keyOf: (item: T) => string,
): Paged<T> {
  const [older, setOlder] = useKept<Page<T> | null>(`pages:${name}`, null);
  const [state, setState] = useState<Paged<T>["state"]>("idle");
  const last = older ?? first;
  const loadMore = async () => {
    if (state === "loading") return;
    setState("loading");
    try {
      const page = await load(last?.cursor ?? null);
      if (!page) throw new Error("The list is gone");
      setOlder({ items: [...(older?.items ?? []), ...page.items], cursor: page.cursor });
      setState("idle");
    } catch {
      setState("failed");
    }
  };
  // A newer first page can overlap with what was loaded after the old one.
  const items = [...new Map([...(first?.items ?? []), ...(older?.items ?? [])].map((i) => [keyOf(i), i])).values()];
  return { items, more: !last || last.cursor !== null, state, loadMore };
}
