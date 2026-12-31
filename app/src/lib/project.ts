import type { RepoSummary } from "../../contract";

/** The names are in index.css under `[data-project=...]`. */
export const PROJECT_COLORS = ["blue", "cyan", "violet", "pink", "steel"] as const;
export type ProjectColor = (typeof PROJECT_COLORS)[number];

/**
 * The colour of a project, from its name and nothing else, so it is the same
 * on every screen and every device. With more projects than colours they come
 * back, so the name is always next to it.
 */
export function projectColor(name: string): ProjectColor {
  // FNV-1a: short, and names that look alike end up apart.
  let hash = 0x811c9dc5;
  for (let i = 0; i < name.length; i++) hash = Math.imul(hash ^ name.charCodeAt(i), 0x01000193);
  return PROJECT_COLORS[(hash >>> 0) % PROJECT_COLORS.length]!;
}

/** What something happened in last comes first, and what is hidden last. */
export const byRecent = (repos: readonly RepoSummary[]): RepoSummary[] =>
  [...repos].sort((a, b) => Number(a.hidden) - Number(b.hidden) || (b.last_activity_at ?? 0) - (a.last_activity_at ?? 0));

/** Nothing happened in it for this long, in seconds: then it stands under the others. */
export const QUIET_AFTER = 14 * 86_400;

const plain = (text: string): string => text.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
/** Those whose name has it in it. Spaces, dashes and capitals make no difference. */
export const named = <T extends { name: string }>(repos: readonly T[], text: string): T[] =>
  repos.filter(({ name }) => plain(name).includes(plain(text)));
