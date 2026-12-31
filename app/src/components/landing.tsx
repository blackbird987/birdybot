import { createContext, type RefObject, use, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { type ViewItem, unfolded } from "../lib/fold";
import { folded, placesOf } from "../lib/words";
import { usePageMemory } from "../lib/pages";

/*
 * Opening a session at something that was said: which item that is, what has to be
 * open for it, and the line itself on the screen with its words marked for a while.
 */

/** Under what name a page keeps the words somebody looked for, folded. Only in memory, never in an address. */
export const WORDS = "words";

/** The key of the item a session was opened at. */
export const TargetContext = createContext<string | null>(null);

/** Whether what a session was opened at is in one of these, so that what folds them away begins open. */
export function useHolds(items: readonly ViewItem[]): boolean {
  const target = use(TargetContext);
  return target !== null && unfolded(items).some(({ key }) => key === target);
}

/** Where a session was opened at, by what it is and not by its key: that one changes when more comes in above it. */
export const foldName = (what: string, key: string, holds: boolean): string => `${what}:${holds ? "target" : key}`;

const itemElement = (root: HTMLElement | null, key: string): HTMLElement | null =>
  [...(root?.querySelectorAll<HTMLElement>("[data-item]") ?? [])].find((e) => e.dataset.item === key) ?? null;

const BLOCK = "p,li,pre,h1,h2,h3,h4,h5,h6,td,th,blockquote,dt,dd,div,section";

/** What can be read in it: not what is on its buttons, unless that is a heading. */
function textsIn(element: HTMLElement): Text[] {
  const texts: Text[] = [];
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const around = node.parentElement;
    const button = around?.closest("button, time, [role=button]");
    if (button && !button.closest("h1,h2,h3,h4,h5,h6")) continue;
    texts.push(node as Text);
  }
  return texts;
}

/** The words where they are closest together, as they are on the page. In more than one piece of text they still count. */
export function findWords(element: HTMLElement, words: readonly string[]): Range[] {
  if (words.length === 0) return [];
  let text = "";
  let block: Element | null = null;
  const starts: { node: Text; from: number }[] = [];
  for (const node of textsIn(element)) {
    const within = node.parentElement!.closest(BLOCK);
    if (within !== block && text !== "") text += "\n";
    block = within;
    starts.push({ node, from: text.length });
    text += node.data;
  }
  const found = placesOf(text, words).map(([from, to]) => {
    const here = folded(text.slice(from, to)).text;
    return { from, to, has: words.filter((word) => here.includes(word)) };
  });
  const all = new Set(found.flatMap(({ has }) => has)).size;
  let best: [first: number, last: number] | null = null;
  const inside = new Map<string, number>();
  for (let first = 0, last = 0; last < found.length; last += 1) {
    for (const word of found[last]!.has) inside.set(word, (inside.get(word) ?? 0) + 1);
    while (inside.size === all) {
      if (!best || found[last]!.to - found[first]!.from < found[best[1]]!.to - found[best[0]]!.from) best = [first, last];
      for (const word of found[first]!.has) {
        const left = inside.get(word)! - 1;
        if (left > 0) inside.set(word, left);
        else inside.delete(word);
      }
      first += 1;
    }
  }
  if (!best) return [];
  /** The node that has this character, and how far into it. */
  const point = (at: number): [Text, number] => {
    const { node, from } = starts.findLast((start) => start.from <= at) ?? starts[0]!;
    return [node, Math.min(at - from, node.length)];
  };
  return found.slice(best[0], best[1] + 1).map(({ from, to }) => {
    const range = document.createRange();
    const [end, upTo] = point(to - 1);
    range.setStart(...point(from));
    range.setEnd(end, Math.min(upTo + 1, end.length));
    return range;
  });
}

/** How a mark goes away: a little less of it each time, see index.css. */
const MARKS = ["found", "found-less", "found-least"];
const MARKED_MS = 6_000;
const STEP_MS = 180;

const clearMarks = () => MARKS.forEach((name) => CSS.highlights.delete(name));

/** Marks the words in it, or all of it. The function takes that away at once. */
function mark(element: HTMLElement, words: readonly string[]): () => void {
  const canMark = typeof Highlight !== "undefined" && "highlights" in CSS;
  if (!canMark || findWords(element, words).length === 0) {
    element.dataset.found = "";
    const timer = window.setTimeout(() => delete element.dataset.found, MARKED_MS);
    return () => {
      window.clearTimeout(timer);
      delete element.dataset.found;
    };
  }
  let step = 0;
  const draw = () => {
    clearMarks();
    CSS.highlights.set(MARKS[step]!, new Highlight(...findWords(element, words)));
  };
  draw();
  // The colours of code come in later, and are other pieces of text.
  const changes = new MutationObserver(draw);
  changes.observe(element, { childList: true, subtree: true, characterData: true });
  const over = () => {
    changes.disconnect();
    window.clearTimeout(timer);
    clearMarks();
  };
  const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  const less = () => {
    step += 1;
    if (calm || step >= MARKS.length) return over();
    draw();
    timer = window.setTimeout(less, STEP_MS);
  };
  let timer = window.setTimeout(less, MARKED_MS);
  return over;
}

/** What of the screen is free, below the bar at the top. */
const FROM_TOP = 0.3;

/**
 * Gives what a page scrolls to when it opens at `target`. With words, the line they are on
 * is on the screen, also when it is far down a long answer or in a part that was folded.
 */
export function useLanding(root: RefObject<HTMLElement | null>, target: string | null): () => HTMLElement | null {
  const { kept } = usePageMemory();
  const [landing, setLanding] = useState<{ nth: number; opened: boolean } | null>(null);
  const unmark = useRef<(() => void) | null>(null);
  useLayoutEffect(() => {
    const element = landing && target !== null && itemElement(root.current, target);
    if (!element) return;
    const words = (kept.get(WORDS) as string[] | undefined) ?? [];
    const [line] = findWords(element, words);
    const folds = line?.startContainer.parentElement?.closest<HTMLElement>("[hidden]");
    if (folds && !landing.opened) {
      // As if the browser itself had found it there: that part opens, and then we look again.
      folds.dispatchEvent(new Event("beforematch"));
      setLanding({ ...landing, opened: true });
      return;
    }
    const box = line?.getBoundingClientRect?.();
    if (box && box.bottom > window.innerHeight * (1 - FROM_TOP)) {
      window.scrollBy({ top: box.top - window.innerHeight * FROM_TOP, behavior: "instant" });
    }
    element.tabIndex = -1;
    element.focus({ preventScroll: true });
    unmark.current?.();
    unmark.current = mark(element, words);
    // Only when it lands: from here on nothing moves what is read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [landing]);
  useEffect(() => () => unmark.current?.(), []);
  return useCallback(() => {
    const element = target === null ? null : itemElement(root.current, target);
    if (element) setLanding((was) => ({ nth: (was?.nth ?? 0) + 1, opened: false }));
    return element;
  }, [root, target]);
}
