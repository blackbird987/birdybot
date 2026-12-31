import { Search as SearchIcon } from "lucide-react";
import { useCallback, useEffect } from "react";
import { type Pages, usePages } from "../lib/pages";
import { searchHref } from "../lib/router";
import { isPlainTap } from "./links";
import { buttonVariants } from "./ui/button";

/*
 * The ways to the search page. A phone only brings up its keyboard for a field that
 * gets it in the tap itself, and the field is on the next page. So the tap gives it
 * to one that nobody sees, and the page takes it over with what was typed until then.
 */

let stand: HTMLInputElement | null = null;
/** The page did not come, so nobody needs the keyboard. */
const PATIENCE = 2000;

function holdKeyboard(): void {
  stand?.remove();
  const field = document.createElement("input");
  field.type = "search";
  field.setAttribute("aria-label", "Search");
  // 16 px at least: under that an iPhone zooms in on it.
  field.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px;pointer-events:none";
  document.body.append(field);
  field.focus({ preventScroll: true });
  stand = field;
  setTimeout(() => {
    field.remove();
    if (stand === field) stand = null;
  }, PATIENCE);
}

/** For the field of the page. Gives what was typed before it was there. */
export function takeKeyboard(field: HTMLInputElement): string {
  const typed = stand?.value ?? "";
  field.focus({ preventScroll: true });
  stand?.remove();
  stand = null;
  return typed;
}

export const SEARCH_FIELD = "search-words";

/** Always an empty page: who wants the last one back goes back. */
function toSearch(pages: Pages, href: string): void {
  const field = document.getElementById(SEARCH_FIELD) as HTMLInputElement | null;
  if (field) {
    field.focus();
    field.select();
    return;
  }
  pages.delete(searchHref());
  holdKeyboard();
  window.location.hash = href;
}

/** `project`: only in this one, until you ask for all of them. */
export function SearchLink({ project }: { project: string | null }) {
  const pages = usePages();
  const href = searchHref(project);
  return (
    <a
      href={href}
      aria-label={project === null ? "Search" : "Search in this project"}
      className={buttonVariants({ variant: "icon" })}
      onClick={(event) => {
        if (!isPlainTap(event)) return;
        event.preventDefault();
        toSearch(pages, href);
      }}
    >
      <SearchIcon aria-hidden />
    </a>
  );
}

const TYPES = "input, textarea, select, [contenteditable]:not([contenteditable='false'])";

/** `/` and Ctrl K on a computer. Not while something is typed or asked. */
export function useSearchKeys(on: boolean): void {
  const pages = usePages();
  const go = useCallback(() => toSearch(pages, searchHref()), [pages]);
  useEffect(() => {
    if (!on) return;
    const listen = (event: KeyboardEvent) => {
      const slash = event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey;
      const k = event.key.toLowerCase() === "k" && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey;
      if ((!slash && !k) || event.defaultPrevented || event.repeat || event.isComposing) return;
      if (document.querySelector("dialog[open]")) return;
      if (event.target instanceof Element && event.target.closest(TYPES)) return;
      event.preventDefault();
      go();
    };
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, [on, go]);
}
