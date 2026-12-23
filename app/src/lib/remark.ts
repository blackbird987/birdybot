import type { Paragraph, PhrasingContent, Root, RootContent } from "mdast";

/*
 * Two small changes to the parsed markdown of a message. Both only rearrange
 * what is there: no text is added, and nothing is read as HTML.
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
    if (first?.type !== "paragraph" || first.children.some((c) => c.type === "strong")) return;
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
