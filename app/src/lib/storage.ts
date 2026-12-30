/** localStorage, or this page's own memory in a browser that keeps nothing or is full. */
export function createStorage() {
  const memory = new Map<string, string | null>();
  return {
    read(key: string): string | null {
      const here = memory.get(key);
      if (here !== undefined) return here;
      try {
        return localStorage.getItem(key);
      } catch {
        return null;
      }
    },
    write(key: string, value: string | null) {
      try {
        if (value === null) localStorage.removeItem(key);
        else localStorage.setItem(key, value);
        memory.delete(key);
      } catch {
        memory.set(key, value);
      }
    },
    /** What comes after `prefix`, for every key that starts with it. */
    under(prefix: string): string[] {
      const keys = new Set([...memory.keys()].filter((key) => memory.get(key) !== null));
      try {
        for (const key of Object.keys(localStorage)) if (!memory.has(key)) keys.add(key);
      } catch {
        // Then there is only what this page has.
      }
      return [...keys].filter((key) => key.startsWith(prefix)).map((key) => key.slice(prefix.length));
    },
  };
}
