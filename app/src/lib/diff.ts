export interface DiffLine {
  kind: "add" | "del" | "same" | "head";
  text: string;
}

export interface Diff {
  lines: DiffLine[];
  added: number;
  removed: number;
  /** From its own header, null when it has none. */
  file: string | null;
}

const HEAD = /^(diff |index |@@|new file|deleted file|similarity |rename |\\ )/;

/**
 * Reads a diff for its colours. Only a block that says it is one: a list with
 * dashes in any other block is not something that was removed.
 */
export function readDiff(language: string | null, text: string): Diff | null {
  if (language !== "diff" && language !== "patch") return null;
  const all = text.split("\n");
  const lines = all.map((line, n): DiffLine => {
    // The two lines with the file names, not a removed line that starts with dashes.
    const names =
      (line.startsWith("--- ") && all[n + 1]?.startsWith("+++ ")) ||
      (line.startsWith("+++ ") && all[n - 1]?.startsWith("--- "));
    if (names || HEAD.test(line)) return { kind: "head", text: line };
    if (line.startsWith("+")) return { kind: "add", text: line };
    if (line.startsWith("-")) return { kind: "del", text: line };
    return { kind: "same", text: line };
  });
  const count = (kind: DiffLine["kind"]) => lines.filter((l) => l.kind === kind).length;
  const name = (before: string) => lines.find((l) => l.kind === "head" && l.text.startsWith(before))?.text.slice(4);
  // A file that is gone only has its old name.
  const file = [name("+++ "), name("--- ")].find((n) => n !== "/dev/null");
  return {
    lines,
    added: count("add"),
    removed: count("del"),
    file: file?.replace(/^[ab]\//, "") ?? null,
  };
}
