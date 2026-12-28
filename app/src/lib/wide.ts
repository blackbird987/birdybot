import { createContext, use, useCallback, useSyncExternalStore } from "react";
import { goBack, homeHref } from "./router";

/** Room for the list next to the page. The same width as `lg` in the classes. */
const WIDE = "(min-width: 64rem)";

// Not there in a test, and then it is a phone.
const query = (): MediaQueryList | null => (typeof window.matchMedia === "function" ? window.matchMedia(WIDE) : null);

function listen(changed: () => void): () => void {
  const wide = query();
  wide?.addEventListener("change", changed);
  return () => wide?.removeEventListener("change", changed);
}

export const useWide = (): boolean => useSyncExternalStore(listen, () => query()?.matches ?? false);

/** Whether the list of sessions is next to the page. */
export const SidebarContext = createContext(false);

export const useSidebar = (): boolean => use(SidebarContext);

/**
 * Away from a page that is done with. That is back to where you came from, but
 * with the list next to it that would be whichever session was open before.
 */
export function useAway(): () => void {
  const sidebar = useSidebar();
  return useCallback(() => {
    if (sidebar) window.location.hash = homeHref();
    else goBack(homeHref());
  }, [sidebar]);
}
