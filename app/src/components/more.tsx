import { ChevronDown } from "lucide-react";
import { type ReactNode, useState } from "react";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/** The first `first` of a list, then "and N more" that opens the rest. */
export function More<T>({
  items,
  first,
  render,
  noun = "more",
  className,
}: {
  items: readonly T[];
  first: number;
  render: (item: T) => ReactNode;
  noun?: string;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const left = items.length - first;
  return (
    <>
      {(open ? items : items.slice(0, first)).map(render)}
      {left > 0 && !open && (
        <li>
          <Button variant="ghost" className={cn("w-full", className)} onClick={() => setOpen(true)}>
            and {left} {noun}
            <ChevronDown aria-hidden />
          </Button>
        </li>
      )}
    </>
  );
}
