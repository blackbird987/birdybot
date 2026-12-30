/* Sessions done something with at once, in words. */

export const named = (title: string): string => title || "This session";

export const sessions = (n: number): string => (n === 1 ? "1 session" : `${n} sessions`);

/** One that was left as it was. */
export interface Stayed {
  title: string;
  why: string;
}

/** `Tide table: its branch is not merged yet`. */
export const whyStayed = ({ title, why }: Stayed): string => `${named(title)}: ${why.charAt(0).toLowerCase()}${why.slice(1)}`;
