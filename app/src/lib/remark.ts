import type { Blockquote, Heading, Paragraph, PhrasingContent, Root, RootContent } from "mdast";

/*
 * Small changes to the parsed markdown of a message. They only rearrange what
 * is there: no text is added, and nothing is read as HTML.
 */

/** The end of a sentence, with what belongs to it. */
const SENTENCE_END = /[.!?:](?=\s|$)|\n/;
/** Bold is for one line. Longer than this and it is just a heavy paragraph. */
const LEAD_MAX = 180;

const lengthOf = (node: PhrasingContent): number => {
  if ("value" in node) return node.value.length;
  return "children" in node ? node.children.reduce((sum, child) => sum + lengthOf(child), 0) : 0;
};

/** Makes the first sentence bold, unless the writer made something bold there. */
export function remarkLead() {
  return ({ children }: Root): void => {
    const first = children[0];
    if (first?.type !== "paragraph" || first.children.some((c) => c.type === "strong" || c.data?.hName === "small")) return;
    const lead: PhrasingContent[] = [];
    const rest = [...first.children];
    for (let node = rest.shift(); node; node = rest.shift()) {
      const end = node.type === "text" ? node.value.search(SENTENCE_END) : -1;
      if (node.type !== "text" || end < 0) {
        lead.push(node);
        continue;
      }
      lead.push({ type: "text", value: node.value.slice(0, end + 1).trimEnd() });
      const after = node.value.slice(end + 1);
      // The line break itself stays in front of what follows.
      if (after) rest.unshift({ type: "text", value: node.value[end] === "\n" ? `\n${after}` : after });
      break;
    }
    if (lead.reduce((sum, node) => sum + lengthOf(node), 0) > LEAD_MAX) return;
    first.children = [{ type: "strong", children: lead } satisfies Paragraph["children"][number], ...rest];
  };
}

/** How Discord marks a line that is a note beside the text. */
const SMALL = "-# ";

/** Lines that Discord shows small and grey are that here too. */
export function remarkSmall() {
  return ({ children }: Root): void => {
    for (const block of children) {
      if (block.type !== "paragraph") continue;
      const lines: PhrasingContent[][] = [[]];
      for (const node of block.children) {
        const [first, ...more] = node.type === "text" ? node.value.split("\n") : [node];
        const part = (piece: string | PhrasingContent): PhrasingContent[] =>
          typeof piece !== "string" ? [piece] : piece ? [{ type: "text", value: piece }] : [];
        lines.at(-1)!.push(...part(first!));
        lines.push(...more.map(part));
      }
      if (!lines.some(isSmall)) continue;
      block.children = lines.flatMap((line, n) => {
        const end: PhrasingContent[] = n < lines.length - 1 ? [{ type: "text", value: "\n" }] : [];
        return isSmall(line) ? [small(line), ...end] : [...line, ...end];
      });
    }
  };
}

const isSmall = ([first]: PhrasingContent[]): boolean => first?.type === "text" && first.value.startsWith(SMALL);

const small = ([first, ...rest]: PhrasingContent[]): PhrasingContent => ({
  type: "emphasis",
  data: { hName: "small" },
  children: first?.type === "text" ? [{ ...first, value: first.value.slice(SMALL.length) }, ...rest] : rest,
});

const eachHeading = (nodes: readonly RootContent[], visit: (h: Extract<RootContent, { type: "heading" }>) => void) => {
  for (const node of nodes) {
    if (node.type === "heading") visit(node);
    else if ("children" in node) eachHeading(node.children as RootContent[], visit);
  }
};

/**
 * Puts the headings of a message under those of the page: the highest one in
 * it becomes `from`, the next one after that, without a level left out.
 */
export function remarkHeadings({ from }: { from: number }) {
  return ({ children }: Root): void => {
    const depths = new Set<number>();
    eachHeading(children, (h) => depths.add(h.depth));
    const order = [...depths].sort((a, b) => a - b);
    eachHeading(children, (h) => {
      h.depth = Math.min(6, from + order.indexOf(h.depth)) as typeof h.depth;
    });
  };
}

/** What a marked block is about. The same three as in Discord's copy, see `_MARKS` in bot/discord/formatter.py. */
export type Mark = "result" | "warning" | "decision";
const MARKS: Record<string, Mark> = {
  note: "result",
  tip: "result",
  warning: "warning",
  caution: "warning",
  important: "decision",
};
const MARK_LINE = /^\[!(\w+)\][ \t]*(?:\n|$)?/;

const eachBlock = (nodes: readonly RootContent[], visit: (node: RootContent) => void) => {
  for (const node of nodes) {
    visit(node);
    if ("children" in node) eachBlock(node.children as RootContent[], visit);
  }
};

const markOf = (node: RootContent): unknown =>
  node.type === "blockquote" ? node.data?.hProperties?.["data-mark"] : undefined;

function mark(quote: Blockquote) {
  const [first] = quote.children;
  const start = first?.type === "paragraph" ? first.children[0] : undefined;
  if (first?.type !== "paragraph" || start?.type !== "text") return;
  const [line, word = ""] = MARK_LINE.exec(start.value) ?? [];
  const found = MARKS[word.toLowerCase()];
  if (!line || !found) return;
  start.value = start.value.slice(line.length);
  // What comes after it can start with the line break itself.
  if (!start.value) first.children.shift();
  if (first.children[0]?.type === "break") first.children.shift();
  if (first.children.length === 0) quote.children.shift();
  quote.data = { ...quote.data, hProperties: { ...quote.data?.hProperties, "data-mark": found } };
}

/** A quote that starts with `[!NOTE]` or another word we know is a marked block. */
export function remarkMarks() {
  return ({ children }: Root): void =>
    eachBlock(children, (node) => {
      if (node.type === "blockquote") mark(node);
    });
}

/** Between what these hold there is no text, but it does not run on either. */
const APART = new Set(["blockquote", "list", "listItem", "table", "tableRow"]);

const plainOf = (node: RootContent): string => {
  if ("value" in node) return node.type === "html" ? "" : node.value;
  return "children" in node ? (node.children as RootContent[]).map(plainOf).join(APART.has(node.type) ? " " : "") : "";
};

/** A line that is only bold is what most answers have for a heading. Longer than this and it is a sentence. */
const BOLD_HEADING_MAX = 80;
/** Under every real heading. */
const BOLD_LEVEL = 7;

/** How high a heading this is, or null. By its form alone: markdown's own, or one line that is all bold. */
function levelOf(node: RootContent): number | null {
  if (node.type === "heading") return node.depth;
  if (node.type !== "paragraph" || node.children.length !== 1 || node.children[0]!.type !== "strong") return null;
  const text = plainOf(node).trim();
  return text.length > 0 && text.length <= BOLD_HEADING_MAX && !/[?.:\n]$|\n/.test(text) ? BOLD_LEVEL : null;
}

const HINT_MAX = 160;

/** The start of what a folded part says, as one line. Code and the cells of a table say little that way. */
function hintOf(nodes: readonly RootContent[]): string {
  let text = "";
  for (const node of nodes) {
    text += ` ${node.type === "code" || node.type === "table" ? "" : plainOf(node)}`;
    if (text.length > HINT_MAX) break;
  }
  return text.replace(/\s+/g, " ").trim().slice(0, HINT_MAX);
}

/** One heading and all under it. `hProperties` is what the component gets, see `Part` in components/markdown.tsx. */
interface Section {
  type: "section";
  children: RootContent[];
  data: { hName: "part"; hProperties: Record<string, string> };
}

/**
 * Puts a long answer in parts that can be folded, one for each heading. What
 * the owner has to see stays open: all before the first heading, or the first
 * part when there is nothing before it, a part with a warning or a decision in
 * it, and a last part that ends on a question.
 *
 * Before `remarkLead`, which makes a bold line of its own. After `remarkMarks`.
 */
export function remarkFold() {
  return (root: Root): void => {
    const levels = root.children.map(levelOf);
    const counts = new Map<number, number>();
    for (const level of levels) if (level !== null) counts.set(level, (counts.get(level) ?? 0) + 1);
    if ([...counts.values()].reduce((sum, n) => sum + n, 0) < 2) return;
    const order = [...counts.keys()].sort((a, b) => a - b);
    // One title above all the rest is no part: the parts are under it.
    const at = order.find((level) => counts.get(level)! > 1) ?? order[0]!;
    const lowest = Math.min(6, (order.filter((level) => level < BOLD_LEVEL).at(-1) ?? 0) + 1) as Heading["depth"];

    const children: (RootContent | Section)[] = [];
    const parts: Section[] = [];
    let part: Section | null = null;
    root.children.forEach((node, n) => {
      const level = levels[n]!;
      if (level !== null && level <= at) part = null;
      const bold = level === BOLD_LEVEL && node.type === "paragraph" ? node.children[0]! : null;
      const own: RootContent =
        bold?.type === "strong" ? { type: "heading", depth: lowest, children: bold.children, position: node.position } : node;
      if (level === at) {
        part = { type: "section", children: [own], data: { hName: "part", hProperties: {} } };
        parts.push(part);
        children.push(part);
      } else (part?.children ?? children).push(own);
    });

    parts.forEach((section, n) => {
      const inside = section.children.slice(1);
      let shows = inside.length === 0 || (n === 0 && children[0] === section);
      eachBlock(inside, (node) => {
        const mark = markOf(node);
        if (mark === "warning" || mark === "decision") shows = true;
      });
      const last = inside.at(-1);
      if (section === children.at(-1) && last && plainOf(last).trimEnd().endsWith("?")) shows = true;
      section.data.hProperties = { "data-part": String(n), ...(shows ? {} : { "data-hint": hintOf(inside) }) };
    });
    root.children = children as RootContent[];
  };
}

/** Nothing to say something about. */
const NO_PIECE = new Set<string>(["thematicBreak", "definition", "footnoteDefinition"]);

/**
 * Marks what you can make a remark on: every block, and in a list every item.
 * `data-from` and `data-to` are where it stands in the text of the message, so
 * what goes to the bot is what the session wrote and not what is drawn here.
 * The title of a part that folds is a button already.
 *
 * After everything that looks at what the blocks are.
 */
export function remarkPieces() {
  const where = ({ position }: RootContent): Record<string, string> | null => {
    const [from, to] = [position?.start.offset, position?.end.offset];
    return from === undefined || to === undefined ? null : { "data-from": String(from), "data-to": String(to) };
  };
  const pieces = (nodes: readonly RootContent[]): RootContent[] =>
    nodes.map((node) => {
      if (node.type === "list") {
        for (const item of node.children) item.data = { ...item.data, hProperties: { ...item.data?.hProperties, ...where(item) } };
        return node;
      }
      const place = where(node);
      if (!place || NO_PIECE.has(node.type)) return node;
      return { type: "piece", children: [node], data: { hName: "piece", hProperties: place } } as unknown as RootContent;
    });
  return (root: Root): void => {
    root.children = root.children.flatMap((node) => {
      if ((node.type as string) !== "section") return pieces([node]);
      const section = node as unknown as Section;
      const [title, ...inside] = section.children;
      const folds = "data-hint" in section.data.hProperties;
      section.children = [...(folds ? [title!] : pieces([title!])), ...pieces(inside)];
      return [node];
    });
  };
}

/** The id of a thread, bare or the way Discord writes a link to one. */
const THREAD_ID = /<#(\d{17,20})>|(?<!\d)\d{17,20}(?!\d)/g;

/**
 * Every number in the text that can be the id of a thread becomes an element
 * of its own. Whether it is one is up to `ThreadName` in components/markdown.tsx.
 * Not in code, and not in the words of a link.
 */
export function remarkThreads() {
  const inside = (parent: { children: RootContent[] }): void => {
    parent.children = parent.children.flatMap((node): RootContent[] => {
      if (node.type !== "text") {
        if ("children" in node && node.type !== "link" && node.type !== "linkReference") inside(node as { children: RootContent[] });
        return [node];
      }
      const parts: RootContent[] = [];
      let at = 0;
      for (const found of node.value.matchAll(THREAD_ID)) {
        if (found.index > at) parts.push({ type: "text", value: node.value.slice(at, found.index) });
        const named = { hName: "thread", hProperties: { "data-thread": found[1] ?? found[0] } };
        parts.push({ type: "emphasis", data: named, children: [{ type: "text", value: found[0] }] });
        at = found.index + found[0].length;
      }
      if (at === 0) return [node];
      if (at < node.value.length) parts.push({ type: "text", value: node.value.slice(at) });
      return parts;
    });
  };
  return (root: Root): void => inside(root);
}
