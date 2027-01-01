import type { ReactNode } from "react";
import { when } from "../lib/format";
import { cn } from "../lib/utils";

/**
 * The bot cannot reach Discord. Everything here goes on, and Discord gets its copy
 * later. All words about that are in this file (see scripts/test_app_build.py).
 */

/** Under something that is said here and is not in Discord yet. */
export const LATE = "Discord gets this later";

/** One quiet line, for as long as it lasts. The bot only says since when after a minute. */
export function awayLine(answer: { discord_away_since?: number | null } | null, className?: string): ReactNode {
  const since = answer?.discord_away_since;
  if (since == null) return null;
  return (
    <p role="status" className={cn("rounded-[0.875rem] border bg-muted px-4 py-2.5 text-sm text-medium", className)}>
      {`Discord can\u2019t be reached since ${when(since, Date.now() / 1000)}. Your sessions go on here.`}
    </p>
  );
}
