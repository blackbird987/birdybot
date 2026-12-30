import type { ReactNode } from "react";
import { replaceAddress } from "../lib/router";
import { cn } from "../lib/utils";
import { isPlainTap } from "./links";

/** Two sides of one page, under its header. */
export const Tabs = ({ label, children }: { label: string; children: ReactNode }) => (
  <nav aria-label={label} className="mx-3 mt-4 flex gap-1 rounded-[0.9375rem] bg-card p-1">
    {children}
  </nav>
);

/** One half of the switch. It takes the place of the other, so Back leaves the page. */
export const TabLink = ({ href, current, count = 0, children }: {
  href: string;
  current: boolean;
  count?: number;
  children: ReactNode;
}) => (
  <a
    href={href}
    aria-current={current ? "page" : undefined}
    onClick={(event) => {
      if (!isPlainTap(event)) return;
      event.preventDefault();
      if (!current) replaceAddress(href);
    }}
    className={cn(
      // As high to tap as the whole switch.
      "relative flex min-h-10 flex-1 items-center justify-center gap-1.5 rounded-[0.6875rem] text-[0.9375rem] font-semibold after:absolute after:-inset-1",
      current ? "bg-[#2a2e36]" : "text-muted-foreground hover:text-foreground",
    )}
  >
    {children}
    {count > 0 && <span className="text-[0.8125rem] font-medium text-muted-foreground tabular-nums">{count}</span>}
  </a>
);
