import { type ReactNode, useId } from "react";
import { cn } from "../lib/utils";
import { Slide } from "./motion";

/**
 * Rounds off what is in it. Each part brings its own background: one that opens
 * slides out from under the part above it, and a panel that is painted to its
 * full size at once would show before that.
 */
export const Panel = ({ className, children }: { className?: string; children: ReactNode }) => (
  <div className={cn("overflow-hidden rounded-panel", className)}>{children}</div>
);

/** A group on a page: its name, how many are in it, and the panels. */
export function Section({
  title,
  count,
  side,
  className,
  children,
}: {
  title: string;
  count?: number;
  /** On the right instead of a count. */
  side?: ReactNode;
  /** Of the title: only a group of sessions has a colour. */
  className?: string;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <Slide>
      <section aria-labelledby={id} className="pt-[1.375rem]">
        <div className="mb-[0.5625rem] flex items-baseline justify-between gap-3 px-5 text-sm">
          <h2 id={id} className={cn("font-semibold", className)}>
            {title}
          </h2>
          {side ?? <span className="text-muted-foreground tabular-nums">{count}</span>}
        </div>
        <div className="space-y-2 px-3">{children}</div>
      </section>
    </Slide>
  );
}

/** Where a group has nothing in it. */
export const Empty = ({ children }: { children: ReactNode }) => (
  <p className="rounded-panel border border-dashed px-4 py-5 text-center text-[0.9375rem] text-muted-foreground">
    {children}
  </p>
);
