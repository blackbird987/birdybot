import { useSyncExternalStore } from "react";

export const LOOKS = ["conversation", "dashboard", "dense"] as const;
export type Look = (typeof LOOKS)[number];

/** Which sample the home screen shows. Goes away with the sample data. */
export type Sample = "busy" | "empty";

export type Route =
  | { page: "picker" }
  | { page: "home"; look: Look; sample: Sample }
  | { page: "thread"; look: Look; id: string }
  | { page: "unknown" };

const isLook = (s: string | undefined): s is Look => LOOKS.some((look) => look === s);

/** Hash routes, so any static file server on any path will do. */
export function parseRoute(hash: string): Route {
  const [path = "", query = ""] = hash.replace(/^#/, "").split("?");
  const [look, page, id, ...rest] = path.split("/").filter(Boolean);
  if (look === undefined) return { page: "picker" };
  if (isLook(look) && rest.length === 0) {
    if (page === "home" && id === undefined) {
      const empty = new URLSearchParams(query).get("sample") === "empty";
      return { page: "home", look, sample: empty ? "empty" : "busy" };
    }
    if (page === "thread" && id !== undefined && /^\d+$/.test(id)) {
      return { page: "thread", look, id };
    }
  }
  return { page: "unknown" };
}

export const homeHref = (look: Look, sample: Sample = "busy"): string =>
  `#/${look}/home${sample === "empty" ? "?sample=empty" : ""}`;
export const threadHref = (look: Look, id: string): string => `#/${look}/thread/${id}`;
export const PICKER_HREF = "#/";

function subscribe(onChange: () => void) {
  window.addEventListener("hashchange", onChange);
  return () => window.removeEventListener("hashchange", onChange);
}

export const useHash = (): string => useSyncExternalStore(subscribe, () => window.location.hash);
