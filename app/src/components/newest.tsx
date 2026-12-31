import { ChevronDown, ChevronUp } from "lucide-react";
import { type RefObject, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AT_NEWEST, type Loaded, type ThreadView } from "../lib/data";
import { groupTurns } from "../lib/fold";
import { landingOf, LIVE, newestId, newsOf } from "../lib/newest";
import { usePageMemory } from "../lib/pages";
import { useLanding } from "./landing";
import { useScroll } from "./page";
import { Button } from "./ui/button";

/** Under what name a page keeps the newest that was in sight on it. */
const SEEN = "seen";
/** This much of something has to show before it counts as seen, about two lines. */
const PEEK = 48;
/** What says that somebody is busy with the page. */
const TOUCHES = ["pointerdown", "wheel", "touchmove", "keydown", "input"] as const;

export type Side = "here" | "above" | "below";

const find = (root: HTMLElement | null, spot: string | null): HTMLElement | null =>
  [...(root?.querySelectorAll<HTMLElement>("[data-spot]") ?? [])].find((e) => e.dataset.spot === spot) ?? null;

/** Where it is, seen from the part of the screen that the bars leave free. */
function sideOf(root: HTMLElement, spot: HTMLElement): Side {
  const edge = (bar: string) => root.querySelector(`:scope > ${bar}`)?.getBoundingClientRect();
  const box = spot.getBoundingClientRect();
  const top = Math.max(0, edge("header")?.bottom ?? 0);
  const bottom = edge("footer")?.top ?? window.innerHeight;
  if (Math.min(box.bottom, bottom) - Math.max(box.top, top) >= Math.min(PEEK, box.height)) return "here";
  return box.top < top ? "above" : "below";
}

export interface Newest {
  side: Side;
  /** Where what goes on now is. */
  live: Side;
  /** To the newest, or to another place on the page. */
  go(spot?: string): void;
}

/**
 * Where a session is scrolled to when it opens. The first time that is the
 * newest there is (`landingOf`). Coming back is to the old spot, from memory,
 * and when the first fresh answer brings something newer than what was in
 * sight here before, it goes there once. Not when you did something in the
 * meantime. A session from before the log is empty until its messages are
 * read, and then opens like any other.
 * Opened at something that was said, `target`, it goes there and nowhere else.
 * From then on nothing that comes in moves what you read: `side`
 * says where the newest is, for the button that leads there.
 */
export function useNewest(root: RefObject<HTMLElement | null>, loaded: Loaded<ThreadView | null>, target: string | null = null): Newest {
  const { kept } = usePageMemory();
  const ready = loaded.state === "ready";
  const view = ready ? loaded.value : null;
  const fresh = ready && loaded.fresh;
  const outdated = ready && loaded.outdated;
  const { landing, news } = useMemo(
    () => ({ landing: landingOf(groupTurns(view?.items ?? []), view?.live ?? null), news: newsOf(view?.items ?? []) }),
    [view],
  );
  const [side, setSide] = useState<Side>("here");
  const [live, setLive] = useState<Side>("here");
  /** Until the first answer to what this page asked, or until it does not come. */
  const opening = useRef(true);
  const touched = useRef(false);
  const drawnAt = useRef(0);
  /** Nothing is on it yet, and what was said before the log still comes. */
  const blank = useRef(false);

  const land = useLanding(root, target);
  useScroll(ready, { start: () => land() ?? find(root.current, landing) });
  useLayoutEffect(() => {
    drawnAt.current = window.scrollY;
  }, []);
  useEffect(() => {
    const touch = () => {
      touched.current = true;
    };
    const leave = () => {
      if (document.hidden) touch();
    };
    for (const kind of TOUCHES) window.addEventListener(kind, touch, { passive: true, capture: true });
    document.addEventListener("visibilitychange", leave);
    return () => {
      for (const kind of TOUCHES) window.removeEventListener(kind, touch, { capture: true });
      document.removeEventListener("visibilitychange", leave);
    };
  }, []);

  /** Keeps what is in sight now, and where the newest is. */
  const look = useEffectEvent(() => {
    const page = root.current;
    if (!page || !view || blank.current) return;
    const seen = (kept.get(SEEN) as number | undefined) ?? 0;
    const inSight = (item: { id: number; key: string }) => {
      const spot = item.id > seen ? find(page, item.key) : null;
      return spot !== null && sideOf(page, spot) === "here";
    };
    if (!document.hidden) kept.set(SEEN, Math.max(seen, newestId(news.filter(inSight))));
    const newest = find(page, landing);
    const at = newest ? sideOf(page, newest) : "here";
    setSide(at);
    // The end of a piece is not the end.
    kept.set(AT_NEWEST, at === "here" && !view.piece);
    const going = view.live && find(page, LIVE);
    setLive(going ? sideOf(page, going) : "here");
  });

  const arrive = useEffectEvent(() => {
    if (view?.items.length === 0 && view.before.more) {
      blank.current = true;
      return;
    }
    if (blank.current) {
      // Nobody was reading, so this is the opening, however long it took.
      blank.current = false;
      opening.current = false;
      kept.set(SEEN, newestId(news));
      find(root.current, landing)?.scrollIntoView();
      return;
    }
    if (target !== null) {
      opening.current = false;
      return;
    }
    const seen = kept.get(SEEN) as number | undefined;
    if (seen === undefined) {
      // Never here before, so it has just landed.
      kept.set(SEEN, newestId(news));
      opening.current = false;
    } else if (opening.current && (fresh || outdated)) {
      opening.current = false;
      const newer = news.filter((item) => item.id > seen);
      const next = newer.find((item) => item.key === landing) ?? newer.at(-1);
      // What a finger scrolls has no event of its own until it moved.
      const still = !touched.current && Math.abs(window.scrollY - drawnAt.current) <= 1;
      if (fresh && next && still) (find(root.current, next.key) ?? find(root.current, landing))?.scrollIntoView();
    }
  });
  // After `useScroll`, which puts the page where it was.
  useLayoutEffect(() => {
    if (!view) return;
    arrive();
    look();
  }, [view, fresh, outdated]);

  useEffect(() => {
    if (!ready || !root.current) return;
    const moved = () => look();
    const size = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(moved);
    size?.observe(root.current);
    window.addEventListener("scroll", moved, { passive: true });
    window.addEventListener("resize", moved);
    window.visualViewport?.addEventListener("resize", moved);
    return () => {
      size?.disconnect();
      window.removeEventListener("scroll", moved);
      window.removeEventListener("resize", moved);
      window.visualViewport?.removeEventListener("resize", moved);
    };
  }, [ready, root]);

  const go = (spot = landing) => {
    const target = find(root.current, spot);
    if (!target) return;
    // The button goes away. Somebody who is writing keeps the keyboard.
    if (document.activeElement?.tagName !== "TEXTAREA") {
      target.tabIndex = -1;
      target.focus({ preventScroll: true });
    }
    const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    target.scrollIntoView({ behavior: calm ? "auto" : "smooth" });
  };
  return { side, live, go };
}

/** On top of the bar where you write, so it is never over a keyboard or a note. */
export function ToNewest({ side, go }: Pick<Newest, "side" | "go">) {
  if (side === "here") return null;
  const Arrow = side === "below" ? ChevronDown : ChevronUp;
  return (
    <Button
      variant="icon"
      aria-label="To the newest"
      onMouseDown={(event) => event.preventDefault()}
      onClick={() => go()}
      className="pointer-events-auto absolute end-3.5 bottom-[calc(100%-0.75rem)] mb-0 rounded-full border bg-card text-foreground shadow-lg hover:bg-muted"
    >
      <Arrow aria-hidden />
    </Button>
  );
}
