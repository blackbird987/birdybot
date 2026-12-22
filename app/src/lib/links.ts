const ALLOWED = new Set(["http:", "https:", "discord:"]);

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
