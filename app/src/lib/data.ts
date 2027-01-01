import { createContext, use, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type {
  AccountsResponse, ArchivePage, BotSettings, DevicesResponse, FamilyPage, FamilyRequest, HomeResponse, LatestResponse, LivePageResponse, LiveRowResponse,
  OlderRequest, OlderResponse, PageTicket, ProjectFolders, RepoResponse, SearchRequest, SearchResponse, ThreadRequest, ThreadResponse,
} from "../../contract";
import { foldThread, settleRuns, type ViewItem } from "./fold";
import { useKept, usePageMemory } from "./pages";
import {
  above, below, goesBackTo, joined, oldItems, type OldPart, type Piece, pieceItems, pieceOfLog, pieceOfOld, touches, withLog, withOld, withOlder,
} from "./piece";
import { withoutWaiting } from "./queue";
import { awayBy, noteAway } from "./reach";
import type { PicturePlace, Place, RowPlace, Sample } from "./router";

/** Everything the screens ask for. `now` is here so sample data can hold it still. */
export interface AppData {
  /** Milliseconds between two questions for the same page. Null when it never changes. */
  every: { page: number; thread: number } | null;
  now(): number;
  home(sample: Sample): Promise<HomeResponse>;
  /** Null when there is no such project. */
  repo(name: string): Promise<RepoResponse | null>;
  /** The archive after `cursor`. Null when there is no such project. */
  archive(name: string, cursor: string): Promise<ArchivePage | null>;
  /** What a project shows when it is opened on Home. Null when there is no such project. */
  latest(name: string): Promise<LatestResponse | null>;
  /** What a project puts out. Null when there is no such project. */
  livePage(name: string): Promise<LivePageResponse | null>;
  /** Null when that row is not there, or not any more. */
  liveRow(name: string, place: RowPlace): Promise<LiveRowResponse | null>;
  /** The members of a family that are done. Null when it is no family's parent. */
  family(parentId: string, request: FamilyRequest): Promise<FamilyPage | null>;
  /** Null when there is no such thread. */
  thread(id: string, request: ThreadRequest): Promise<ThreadResponse | null>;
  /** What was said before the log: the last of it, or the page asked for. Null when there is no such thread. */
  older(id: string, request: OlderRequest): Promise<OlderResponse | null>;
  /** Rejects with what is wrong when it can't be had, see lib/gallery.ts. */
  picture(threadId: string, place: PicturePlace): Promise<Blob>;
  /** A file the bot sent, by its place in `files`. Rejects like `picture`. */
  file(threadId: string, place: PicturePlace): Promise<Blob>;
  /** The way into a page a session made, for one load. By its place in `files`, and rejects like `picture`. */
  page(threadId: string, place: PicturePlace): Promise<PageTicket>;
  /** Rejects as `stale` when a newer question of this device came in between. */
  search(request: SearchRequest): Promise<SearchResponse>;
  devices(): Promise<DevicesResponse>;
  accounts(): Promise<AccountsResponse>;
  settings(): Promise<BotSettings>;
  /** What a project can be made of. */
  folders(): Promise<ProjectFolders>;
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
  /**
   * `outdated`: this is what we had, asking again did not work.
   * `fresh`: an answer came in since the page was opened. Until then it is
   * what the page left behind the last time.
   */
  | { state: "ready"; value: T; outdated: boolean; fresh: boolean };

/** How to ask again, of every page that is there. */
const asking = new Set<() => void>();
/** For when something was changed from here, and the page can't know. */
export const askAgain = (): void => asking.forEach((ask) => ask());

const takeFresh = <T>(_: T, fresh: T): T => fresh;

/** Without news a page is still drawn again this often, for the times on it. */
const TICK = 20_000;
/** The longest wait after failures. */
const SLOWEST = 30_000;

/**
 * Loads what a page shows, and asks again every so many milliseconds while
 * somebody can see it. A page that was here before starts with what it had,
 * and `name` tells the answers of one page apart.
 * `load` and `merge` have to stay the same functions for the same page, a new
 * one asks again, and with null nothing is asked. Also gives a way to change the
 * answer that is there, and one to ask right now.
 */
function usePage<T>(
  name: string,
  load: (() => Promise<T>) | null,
  every: number | null,
  merge: (old: T, fresh: T) => T = takeFresh,
): [Loaded<T>, (change: (value: T) => T) => void, () => void] {
  const { answers } = usePageMemory();
  const askNow = useRef(() => {});
  const [loaded, setLoaded] = useState<Loaded<T>>(() =>
    answers.has(name) ? { state: "ready", value: answers.get(name) as T, outdated: false, fresh: false } : { state: "loading" },
  );
  useEffect(() => {
    if (loaded.state === "ready") answers.set(name, loaded.value);
  }, [answers, name, loaded]);

  useEffect(() => {
    if (!load) return;
    /** Counts the questions: only the answer to the last one is news. */
    let asked = 0;
    let failures = 0;
    let timer: number | undefined;
    let last: { fresh: T; drawn: number } | null = null;

    const answer = (fresh: T) => {
      const at = Date.now();
      const same = last?.fresh === fresh;
      const quiet = same && at - last!.drawn < TICK;
      if (!quiet) last = { fresh, drawn: at };
      setLoaded((now) => {
        if (now.state !== "ready") return { state: "ready", value: fresh, outdated: false, fresh: true };
        if (quiet && !now.outdated) return now;
        return { state: "ready", value: same ? now.value : merge(now.value, fresh), outdated: false, fresh: true };
      });
    };
    const noAnswer = () =>
      setLoaded((now) => (now.state === "ready" ? (now.outdated ? now : { ...now, outdated: true }) : { state: "failed" }));

    const ask = () => {
      window.clearTimeout(timer);
      const mine = ++asked;
      const then = (done: () => void) => {
        if (mine !== asked) return;
        done();
        if (every !== null && !document.hidden) {
          timer = window.setTimeout(ask, Math.min(every * 2 ** failures, Math.max(every, SLOWEST)));
        }
      };
      load().then(
        (fresh) =>
          then(() => {
            failures = 0;
            noteAway(null);
            answer(fresh);
          }),
        (error: unknown) =>
          then(() => {
            failures++;
            noteAway(awayBy(error));
            noAnswer();
          }),
      );
    };
    // Also while a question is out: that one can be from before the phone slept.
    const onReturn = () => {
      if (document.hidden) window.clearTimeout(timer);
      else ask();
    };
    ask();
    askNow.current = ask;
    asking.add(ask);
    if (every !== null) {
      document.addEventListener("visibilitychange", onReturn);
      window.addEventListener("online", onReturn);
    }
    return () => {
      asked = -1;
      askNow.current = () => {};
      asking.delete(ask);
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onReturn);
      window.removeEventListener("online", onReturn);
    };
  }, [load, every, merge]);

  const change = useCallback((next: (value: T) => T) => {
    setLoaded((now) => (now.state === "ready" ? { ...now, value: next(now.value) } : now));
  }, []);
  const refresh = useCallback(() => askNow.current(), []);
  return [loaded, change, refresh];
}

/** For the one place that asks, see `HomeContext`. `on`: whether anything shows it now. */
export function useAskHome(sample: Sample, on: boolean): Loaded<HomeResponse> {
  const data = useData();
  const load = useMemo(() => (on ? () => data.home(sample) : null), [data, sample, on]);
  return usePage("home", load, data.every?.page ?? null)[0];
}

/** One answer for the home page and for the list next to every page. */
export const HomeContext = createContext<Loaded<HomeResponse>>({ state: "loading" });

export const useHome = (): Loaded<HomeResponse> => use(HomeContext);

export function useRepo(name: string): Loaded<RepoResponse | null> {
  const data = useData();
  return usePage("repo", useCallback(() => data.repo(name), [data, name]), data.every?.page ?? null)[0];
}

/**
 * What an opened project shows on Home. It does not ask by itself every so many
 * seconds: `news` is what Home knows of the project, and when that changes it
 * asks again. The second is for when it did not work.
 */
export function useLatest(name: string, news: string): [Loaded<LatestResponse | null>, () => void] {
  const data = useData();
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `news` is there to ask again
  const load = useCallback(() => data.latest(name), [data, name, news]);
  const [loaded, , refresh] = usePage(`latest:${name}`, load, null);
  return [loaded, refresh];
}

export function useLivePage(name: string): Loaded<LivePageResponse | null> {
  const data = useData();
  return usePage("live", useCallback(() => data.livePage(name), [data, name]), data.every?.page ?? null)[0];
}

export function useLiveRow(name: string, { card, row }: RowPlace): Loaded<LiveRowResponse | null> {
  const data = useData();
  const load = useCallback(() => data.liveRow(name, { card, row }), [data, name, card, row]);
  return usePage("row", load, data.every?.page ?? null)[0];
}

export function useDevices(): Loaded<DevicesResponse> {
  const data = useData();
  return usePage("devices", data.devices, data.every?.page ?? null)[0];
}

/** `take` puts an answer there that came with something you changed. */
export function useBotSettings(): [Loaded<BotSettings>, take: (now: BotSettings) => void] {
  const data = useData();
  const [loaded, change, refresh] = usePage("settings", data.settings, data.every?.page ?? null);
  const take = useCallback((now: BotSettings) => {
    change(() => now);
    // An answer that is on its way can be from before that.
    refresh();
  }, [change, refresh]);
  return [loaded, take];
}

/** Not asked again by itself: the bot looks at the disk for it. The second does. */
export function useFolders(): [Loaded<ProjectFolders>, () => void] {
  const data = useData();
  const [loaded, , refresh] = usePage("folders", data.folders, null);
  return [loaded, refresh];
}

/** Whether a login still goes on, so there is something to wait for. */
export const goesOn = (signIn: AccountsResponse["sign_in"]): boolean =>
  signIn !== null && signIn.step !== "done" && signIn.step !== "failed";

/** Asks more often while a login goes on. `take` puts an answer there that came with something you did. */
export function useAccounts(): [Loaded<AccountsResponse>, take: (now: AccountsResponse) => void] {
  const data = useData();
  const [quick, setQuick] = useState(false);
  const [loaded, change, refresh] = usePage("accounts", data.accounts, (quick ? data.every?.thread : data.every?.page) ?? null);
  const going = loaded.state === "ready" && goesOn(loaded.value.sign_in);
  if (going !== quick) setQuick(going);
  const take = useCallback((now: AccountsResponse) => {
    change(() => now);
    // An answer that is on its way can be from before that.
    refresh();
  }, [change, refresh]);
  return [loaded, take];
}

export interface ThreadView extends Omit<ThreadResponse, "events"> {
  items: ViewItem[];
  /** What was said before all that. */
  before: Before;
  /** Asks for the newest right now, for when something was sent. */
  refresh(): void;
  /**
   * This is a piece of the conversation, away from its newest: how the session is now,
   * and the pages under what is here. Null when it goes on up to now.
   */
  piece: { state: string; below: Before } | null;
  /** It did not open at the place in its address, but at its newest. */
  lost: Lost | null;
  /** Tries that place once more. */
  again(): void;
}

/** Pages above what is here, from the log and then from before it, or under it. */
export interface Before {
  /** Whether there can be any. */
  more: boolean;
  state: "idle" | "loading" | "failed";
  load(): void;
}

/** About three in four events only change an earlier one, so this is not much to read. */
const PAGE = 300;

/**
 * The newest page of a thread on top of what was already there. The earlier
 * pages stay only when the two touch: a gap between them would not show. And
 * not when text was taken out of the log since: what is here can still have it.
 */
export function mergeNewest(old: ThreadResponse | null, fresh: ThreadResponse | null): ThreadResponse | null {
  const first = fresh?.events[0]?.id;
  if (!old || !fresh?.has_earlier || first === undefined) return fresh;
  const at = old.events.findIndex((e) => e.id === first);
  if (at < 0) return fresh;
  const known = new Set(old.events.map((e) => e.id));
  if (fresh.events.some((e) => e.kind === "removed" && !known.has(e.id))) return fresh;
  return {
    ...fresh,
    events: [...old.events.slice(0, at), ...fresh.events],
    has_earlier: old.has_earlier,
    older_here: old.older_here ?? false,
    linked: { ...old.linked, ...fresh.linked },
  };
}

/** Why a thread did not open at the place in its address: that is gone, this bot can't, or it did not work now. */
export type Lost = "gone" | "unable" | "failed";
/** The piece of a thread around the place in its address. As text: it is part of the conversation now, or why there is none. */
type Held = Piece | "joined" | "left" | Lost | null;

const isLost = (held: Held): held is Lost => held === "gone" || held === "unable" || held === "failed";

/** Whether the newest was in sight the last time, see `useNewest`. */
export const AT_NEWEST = "at newest";

interface HeldPiece {
  /** What is on the screen in place of the newest page. Null while it still comes. */
  piece: Piece | null;
  lost: Lost | null;
  again(): void;
  above: Before;
  below: Before;
}

/**
 * What is around `at`, held apart from the newest page until the two touch: a gap
 * would not show, and an old turn would look like what goes on now. Then it goes on
 * top of that page with `join`, and from there on this is the ordinary conversation.
 */
function usePiece(
  id: string,
  at: Place | null,
  page: ThreadResponse | null,
  [held, setHeld]: [Held, (held: Held) => void],
  join: (piece: Piece) => void,
): HeldPiece {
  const data = useData();
  const { kept, scroll } = usePageMemory();
  const now = useRef(held);
  const hold = useCallback((next: Held) => {
    now.current = next;
    setHeld(next);
  }, [setHeld]);
  const [states, setStates] = useState<{ above: Before["state"]; below: Before["state"] }>({ above: "idle", below: "idle" });
  const busy = useRef({ above: false, below: false });
  /** Counts the pieces: what was asked for another one is not for this one. */
  const nth = useRef(0);

  const wanted = at !== null && held === null;
  const read = page?.latest_id ?? null;
  const known = useRef(read);
  useEffect(() => {
    known.current = read;
  }, [read]);
  useEffect(() => {
    if (!wanted) return;
    const mine = ++nth.current;
    const answer = typeof at === "number"
      ? data.thread(id, { around: at, apart: true, limit: PAGE }).then((found) => (found ? (pieceOfLog(found) ?? "unable") : "gone"))
      : data.older(id, { around: at }).then((found) => (found ? (pieceOfOld(found, known.current ?? 0) ?? "unable") : "gone"));
    answer.catch(() => "failed" as const).then((next) => {
      if (mine === nth.current) hold(next);
    });
    return () => {
      nth.current++;
    };
  }, [data, id, at, wanted, hold]);

  const piece = held !== null && typeof held === "object" ? held : null;
  const together = piece !== null && page !== null && touches(piece, page);
  /** Text was taken out of the log since, and it can still be in here. */
  const stale = piece !== null && (page?.events.some((event) => event.kind === "removed" && event.id > piece.read) ?? false);
  /** So much came in at once that the page begins after the place, see `mergeNewest`. */
  const adrift = held === "joined" && at !== null && page !== null && !goesBackTo(at, page);
  // Before anything of it is drawn, and before `useNewest` looks at what is.
  useLayoutEffect(() => {
    if (stale || (adrift && kept.get(AT_NEWEST) !== true)) {
      scroll.clear();
      hold(null);
    } else if (adrift) hold("left");
    else if (together) {
      join(piece);
      hold("joined");
    }
  }, [stale, adrift, together, piece, join, hold, kept, scroll]);

  const logged = page !== null && page.log_started_at !== null;
  const more = useCallback(async (end: "above" | "below") => {
    const start = now.current;
    if (start === null || typeof start !== "object" || busy.current[end]) return;
    const ask = end === "above" ? above(start, logged) : below(start);
    if (!ask) return;
    const mine = nth.current;
    const say = (state: Before["state"]) => setStates((was) => ({ ...was, [end]: state }));
    busy.current[end] = true;
    say("loading");
    const none = () => Promise.reject(new Error("The thread is gone"));
    try {
      const grow = ask.log
        ? await data.thread(id, { ...ask.log, apart: true, limit: PAGE }).then((found) => found ? (to: Piece) => withLog(to, found, end) : none())
        : await data.older(id, ask.old).then((found) => found ? (to: Piece) => withOld(to, found, end) : none());
      // The other end can have grown in the meantime.
      const here = now.current;
      if (mine === nth.current && here !== null && typeof here === "object") hold(grow(here));
      say("idle");
    } catch {
      say("failed");
    }
    busy.current[end] = false;
  }, [data, id, logged, hold]);

  const again = useCallback(() => {
    scroll.clear();
    hold(null);
  }, [hold, scroll]);
  return useMemo(() => ({
    piece,
    lost: isLost(held) ? held : null,
    again,
    above: { more: piece !== null && above(piece, logged) !== null, state: states.above, load: () => void more("above") },
    below: { more: piece !== null && !together, state: states.below, load: () => void more("below") },
  }), [piece, held, again, logged, together, states, more]);
}

/**
 * The newest page of a thread, folded, growing upwards on request. Where the log has
 * nothing, by itself, and so does the first page from before it when the bot has that.
 * With `at`, first what is around that place, see `usePiece`.
 */
export function useThread(id: string, at: Place | null = null): Loaded<ThreadView | null> {
  const data = useData();
  const holding = useKept<Held>("piece", null);
  /** The newest page is not on the screen, and only says how the thread is now. */
  const apart = at !== null && (holding[0] === null || typeof holding[0] === "object");
  const load = useCallback(() => data.thread(id, apart ? { apart, limit: PAGE } : { limit: PAGE }), [data, id, apart]);
  const [loaded, change, refresh] = usePage("thread", load, data.every?.thread ?? null, mergeNewest);

  const page = loaded.state === "ready" ? loaded.value : null;
  const oldest = page?.events[0]?.id;
  const inLog = page?.has_earlier ?? false;
  const [old, setOld] = useKept<OldPart | null>("older", null);
  const join = useCallback((piece: Piece) => {
    change((now) => now && joined(piece, now));
    if (piece.old) setOld(piece.old);
  }, [change, setOld]);
  const { piece, lost, again, above: abovePiece, below: belowPiece } = usePiece(id, at, page, holding, join);
  const [state, setState] = useState<Before["state"]>("idle");
  const busy = useRef(false);
  const loadBefore = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    setState("loading");
    try {
      if (inLog && oldest !== undefined) {
        const earlier = await data.thread(id, { before: oldest, limit: PAGE });
        if (!earlier) throw new Error("The thread is gone");
        change((now) =>
          // Not when something else came in between.
          now?.events[0]?.id === oldest
            ? {
                ...now,
                events: [...earlier.events, ...now.events],
                has_earlier: earlier.has_earlier,
                older_here: earlier.older_here ?? false,
                linked: { ...earlier.linked, ...now.linked },
              }
            : now,
        );
      } else {
        const older = await data.older(id, old?.cursor ? { before: old.cursor } : {});
        if (!older) throw new Error("The thread is gone");
        setOld(old ? withOlder(old, older, "above") : { messages: older.messages, cursor: older.cursor, hole: older.hole ?? false });
      }
      setState("idle");
    } catch {
      setState("failed");
    }
    busy.current = false;
  }, [data, id, inLog, oldest, change, old, setOld]);
  const more = page !== null && (inLog || (page.log_started_at !== null && (!old || old.cursor !== null)));
  // A page can come back empty with more before it: a long row of status cards.
  const bare = oldest === undefined && !old?.messages.length;
  // The first of what is from before the log costs nobody anything when the bot has it itself.
  const near = !inLog && old === null && page?.older_here === true;
  const alone = more && (bare || near) && !apart && state === "idle";
  useEffect(() => {
    if (alone) void loadBefore();
  }, [alone, loadBefore]);

  const events = page?.events;
  const live = page?.live ?? null;
  const waiting = page?.waiting;
  const logged = useMemo(
    () => withoutWaiting(settleRuns(foldThread(events ?? []), live), waiting ?? []),
    [events, live, waiting],
  );
  const items = useMemo(() => {
    if (piece && page) return pieceItems(piece, page);
    if (inLog || !old) return logged;
    // What came in while the first page was read can be in both.
    const known = new Set(events?.map((event) => event.message_id));
    return [...oldItems({ ...old, messages: old.messages.filter((message) => !known.has(message.id)) }), ...logged];
  }, [piece, page, inLog, old, events, logged]);
  return useMemo(() => {
    if (loaded.state !== "ready" || (page && apart && !piece)) return loaded.state === "ready" ? { state: "loading" } : loaded;
    const shown = page && { ...page, items, refresh, lost, again };
    if (!shown) return { ...loaded, value: null };
    if (!piece) return { ...loaded, value: { ...shown, before: { more, state, load: () => void loadBefore() }, piece: null } };
    return {
      ...loaded,
      value: {
        ...shown,
        // It is about what goes on now, and that is not here.
        live: null, waiting: [], suggested: null,
        linked: { ...piece.log?.linked, ...shown.linked },
        before: abovePiece,
        piece: { state: page.live?.state ?? page.thread.state, below: belowPiece },
      },
    };
  }, [loaded, page, items, more, state, loadBefore, refresh, apart, piece, lost, again, abovePiece, belowPiece]);
}

/** A list that comes in pages. */
export interface Page<T> {
  items: readonly T[];
  cursor: string | null;
}
export interface Paged<T> {
  items: readonly T[];
  /** Whether there can be more than what is here. */
  more: boolean;
  state: "idle" | "loading" | "failed";
  loadMore(): void;
  /** Asks for the first page again, behind what is here. */
  refresh(): void;
}

/**
 * A new first page on top of what was loaded before. Like with a thread, that
 * only stays when the two touch.
 */
export function joinPages<T>(first: Page<T>, before: Page<T> | null, keyOf: (item: T) => string): Page<T> {
  const last = first.items.at(-1);
  if (!before || !last || first.cursor === null) return first;
  if (!before.items.some((item) => keyOf(item) === keyOf(last))) return first;
  const fresh = new Set(first.items.map(keyOf));
  return { items: [...first.items, ...before.items.filter((item) => !fresh.has(keyOf(item)))], cursor: before.cursor };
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
  // With the first page as it was then: a newer one can end before that did.
  const [before, setBefore] = useKept<Page<T> | null>(`pages:${name}`, null);
  const [state, setState] = useState<Paged<T>["state"]>("idle");
  const all = first ? joinPages(first, before, keyOf) : before;
  const loadMore = async () => {
    if (state === "loading") return;
    setState("loading");
    try {
      const page = await load(all?.cursor ?? null);
      if (!page) throw new Error("The list is gone");
      const here = all?.items ?? [];
      const known = new Set(here.map(keyOf));
      setBefore({ items: [...here, ...page.items.filter((item) => !known.has(keyOf(item)))], cursor: page.cursor });
      setState("idle");
    } catch {
      setState("failed");
    }
  };
  const refresh = async () => {
    const page = await load(null).catch(() => null);
    if (page) setBefore(joinPages(page, before, keyOf));
  };
  return { items: all?.items ?? [], more: !all || all.cursor !== null, state, loadMore, refresh };
}
