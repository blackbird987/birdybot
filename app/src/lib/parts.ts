import { createContext, useCallback, useState } from "react";
import { createStorage } from "./storage";

/*
 * Which parts of a long answer the owner opened, kept on this device: an
 * answer that you come back to looks the way you left it. Read at the first
 * draw, so the page is as high as it stays before it is scrolled anywhere.
 */

/** From here on an answer is long enough to fold. Under it, folding hides more than it helps. */
export const FOLD_FROM = 1500;

const KEY = "opened-parts";
/** Answers of which this is kept, the last one opened last. */
const KEEP = 100;

type Opened = [answer: string, parts: number[]][];

const storage = createStorage();

function read(): Opened {
  try {
    const found: unknown = JSON.parse(storage.read(KEY) ?? "[]");
    const isOne = (one: unknown): one is Opened[number] =>
      Array.isArray(one) && typeof one[0] === "string" && Array.isArray(one[1]) && one[1].every((n) => typeof n === "number");
    return Array.isArray(found) ? found.filter(isOne) : [];
  } catch {
    return [];
  }
}

export interface Parts {
  open: readonly number[];
  set(part: number, open: boolean): void;
}

/** For an answer drawn without one, nothing opens and nothing is kept. */
export const PartsContext = createContext<Parts>({ open: [], set: () => {} });

/** `answer`: what tells it from every other one, in any thread. */
export function useParts(answer: string): Parts {
  const [open, setOpen] = useState<readonly number[]>(() => read().find(([key]) => key === answer)?.[1] ?? []);
  const set = useCallback(
    (part: number, opens: boolean) => {
      setOpen((now) => (opens === now.includes(part) ? now : opens ? [...now, part] : now.filter((n) => n !== part)));
      // From what is kept, not from what is drawn: another tab can have opened one too.
      const all = read();
      const before = all.find(([key]) => key === answer)?.[1] ?? [];
      const after = opens ? [...new Set([...before, part])] : before.filter((n) => n !== part);
      const others = all.filter(([key]) => key !== answer);
      const next: Opened = after.length > 0 ? [...others, [answer, after]] : others;
      storage.write(KEY, next.length > 0 ? JSON.stringify(next.slice(-KEEP)) : null);
    },
    [answer],
  );
  return { open, set };
}
