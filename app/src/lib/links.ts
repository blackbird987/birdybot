const ALLOWED = new Set(["http:", "https:"]);

/** The address when it is one we open, else null. Relative ones are not: in a
 * thread they point nowhere. */
export function safeUrl(href: unknown): string | null {
  if (typeof href !== "string") return null;
  try {
    const url = new URL(href);
    return ALLOWED.has(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

/**
 * The thread that an address of Discord names, or null. By its path alone: it
 * only counts for a thread the bot knows, and then it opens here, wherever the
 * address says it leads.
 */
export const linkedThread = (url: string): string | null =>
  /^\/channels\/\d+\/(\d{17,20})(?:\/|$)/.exec(new URL(url).pathname)?.[1] ?? null;
