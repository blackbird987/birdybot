import { ChevronDown } from "lucide-react";
import type { ReactNode } from "react";
import type { Paged } from "../lib/data";
import { useKept } from "../lib/pages";
import { Slide, useFold } from "./motion";
import { Button } from "./ui/button";

/** The first few of a list, then a button that shows the rest. */
export function More<T>({
  name,
  items,
  first,
  children,
}: {
  /** Of this list on its page, to remember that it is open. */
  name: string;
  items: readonly T[];
  first: number;
  children: (items: readonly T[]) => ReactNode;
}) {
  const [open, toggle] = useFold(`more:${name}`);
  const left = items.length - first;
  return (
    <>
      {children(open ? items : items.slice(0, first))}
      {left > 0 && !open && (
        <Slide>
          <Button variant="ghost" className="w-full" onClick={toggle}>
            and {left} more
            <ChevronDown aria-hidden />
          </Button>
        </Slide>
      )}
    </>
  );
}

const STEP = 20;

/** A list that grows, first with what is here and then with what is asked for. */
export function PagedRows<T>({
  name,
  paged,
  first,
  children,
}: {
  name: string;
  paged: Paged<T>;
  first: number;
  children: (items: readonly T[]) => ReactNode;
}) {
  const [shown, setShown] = useKept(`shown:${name}`, first);
  const { items, more, state, loadMore } = paged;
  const grow = () => {
    // After a failure the rows are already asked for, only the page is not in.
    const next = state === "failed" ? shown : shown + STEP;
    setShown(next);
    if (more && items.length < next) loadMore();
  };
  return (
    <>
      {children(items.slice(0, shown))}
      {state === "failed" && (
        <p role="alert" className="px-4 pt-2 text-sm text-medium">
          The rest could not be loaded.
        </p>
      )}
      {(more || items.length > shown) && (
        <Button variant="ghost" className="w-full" disabled={state === "loading"} onClick={grow}>
          {state === "loading" ? "Loading" : state === "failed" ? "Try again" : "Show older"}
          {state === "idle" && <ChevronDown aria-hidden />}
        </Button>
      )}
    </>
  );
}
