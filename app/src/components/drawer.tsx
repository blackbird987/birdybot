import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { FoldArrow, Slide, Unfold, useFold } from "./motion";

/** One of the folds on a project's page, under everything that is active. */
export function Drawer({ name, Icon, title, side, children }: {
  name: string;
  Icon: LucideIcon;
  title: string;
  /** How many there are, or how it is with it. */
  side: string | number | null;
  children: ReactNode;
}) {
  const [open, toggle] = useFold(name);
  return (
    <Slide>
      <section>
        <h2>
          <button
            type="button"
            aria-expanded={open}
            onClick={toggle}
            className="flex min-h-12 w-full items-center gap-[0.8125rem] px-4 py-3 text-start text-medium hover:bg-muted"
          >
            <Icon aria-hidden className="size-[1.3125rem] shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1 truncate">{title}</span>
            <span className="shrink-0 text-[0.8125rem] text-muted-foreground tabular-nums">{side}</span>
            <FoldArrow open={open} />
          </button>
        </h2>
        {open && (
          <Unfold>
            <div>{children}</div>
          </Unfold>
        )}
      </section>
    </Slide>
  );
}
