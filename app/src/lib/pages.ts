import { createContext, use, useCallback, useState } from "react";

/*
 * What a page leaves behind when you go somewhere else: its last answer, how
 * far it was scrolled and what was open on it. Going back to it is instant,
 * and it looks the way you left it.
 *
 * Only in memory, and only for the last few pages.
 */

export interface PageMemory {
  /** The last answers, by what was asked. */
  answers: Map<string, unknown>;
  /** How far each side of it was scrolled. A page without sides has one, "". */
  scroll: Map<string, number>;
  kept: Map<string, unknown>;
  /** Of a thread, from the row that led to it. For before there is an answer. */
  heading: { id: string; title: string; repo: string } | null;
}
export type Pages = Map<string, PageMemory>;

const KEEP = 20;

export const emptyPage = (): PageMemory => ({ answers: new Map(), scroll: new Map(), kept: new Map(), heading: null });

/** The memory of one page. Makes it the last one to be forgotten. */
export function visit(pages: Pages, address: string): PageMemory {
  const page = pages.get(address) ?? emptyPage();
  pages.delete(address);
  pages.set(address, page);
  for (const oldest of pages.keys()) {
    if (pages.size <= KEEP) break;
    pages.delete(oldest);
  }
  return page;
}

export const PagesContext = createContext<Pages>(new Map());

export const usePages = (): Pages => use(PagesContext);

// A component outside of a page gets a memory of its own that nobody reads.
export const PageContext = createContext<PageMemory>(emptyPage());

export const usePageMemory = (): PageMemory => use(PageContext);

/** `useState` that is still there when you come back to the page. */
export function useKept<T>(name: string, initial: T): [T, (value: T) => void] {
  const { kept } = usePageMemory();
  const [value, setValue] = useState<T>(() => (kept.has(name) ? (kept.get(name) as T) : initial));
  const set = useCallback(
    (next: T) => {
      kept.set(name, next);
      setValue(next);
    },
    [kept, name],
  );
  return [value, set];
}
