/** What a media query asks for the list next to the page. */
const WIDE = /min-width/;

const asked = new Set<EventTarget & { matches: boolean; query: string }>();

/**
 * What the page hears about its window. The one of jsdom is always 1024 px
 * wide, just enough for the list next to the page, so every test starts with a
 * phone (`test-setup.ts`). A page that is there already hears of a change.
 */
export function media(matches: (query: string) => boolean): void {
  window.matchMedia = (query: string) => {
    const list = Object.assign(new EventTarget(), { matches: matches(query), query });
    asked.add(list);
    return list as unknown as MediaQueryList;
  };
  for (const list of asked) {
    if (list.matches === matches(list.query)) continue;
    list.matches = !list.matches;
    list.dispatchEvent(new Event("change"));
  }
}

export const phone = (): void => {
  asked.clear();
  media(() => false);
};

/** A computer: the list of sessions is next to the page. */
export const computer = (): void => media((query) => WIDE.test(query));
