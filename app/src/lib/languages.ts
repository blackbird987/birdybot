import { useEffect, useMemo, useState } from "react";

/** The names a session writes behind ``` for what lib/colours.ts can read. */
const NAMES = {
  bash: ["bash", "sh", "shell", "zsh"],
  csharp: ["csharp", "cs", "c#"],
  css: ["css"],
  javascript: ["javascript", "js", "jsx", "mjs", "cjs"],
  json: ["json", "jsonc", "json5"],
  python: ["python", "py"],
  rust: ["rust", "rs"],
  sql: ["sql"],
  typescript: ["typescript", "ts", "tsx"],
  xml: ["xml", "html", "svg"],
  yaml: ["yaml", "yml"],
} as const;
export type Language = keyof typeof NAMES;

const BY_NAME = new Map<string, Language>(
  Object.entries(NAMES).flatMap(([language, names]) => names.map((name) => [name, language as Language] as const)),
);

/** Reading this much takes longer than a tap may. Nobody reads it here either. */
const LONGEST = 20_000;

type Colours = typeof import("./colours");
let loaded: Colours | null = null;

/** The code in pieces, or null: while it loads, when it can't, and for a language we don't know. */
export function useColours(name: string | null, code: string) {
  const language = (code.length <= LONGEST && BY_NAME.get(name?.toLowerCase() ?? "")) || null;
  const [colours, setColours] = useState(loaded);
  useEffect(() => {
    if (!language || colours) return;
    let here = true;
    import("./colours").then(
      (module) => {
        loaded = module;
        if (here) setColours(module);
      },
      // No connection, or a newer version of the app is there. Code reads fine without.
      () => {},
    );
    return () => {
      here = false;
    };
  }, [language, colours]);
  return useMemo(() => (language && colours ? colours.readCode(language, code) : null), [language, colours, code]);
}
