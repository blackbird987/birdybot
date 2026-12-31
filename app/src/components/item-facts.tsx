import type { ItemFact, WaitingItem } from "../../contract";

/** What the lines are, above them. */
const NAMES: { readonly [what in ItemFact["what"]]: string } = {
  key: "Key",
  project: "Project",
  reason: "What for",
  command: "Command",
  folder: "Runs in",
  changes: "What goes out",
  last_try: "The last try",
  commits: "What is new",
  question: "Question",
  working: "Working here now",
};

const isList = ({ what, lines }: ItemFact): boolean => lines.length > 1 || what === "changes" || what === "commits" || what === "working";

function Lines({ fact }: { fact: ItemFact }) {
  const { what, lines } = fact;
  if (what === "command") {
    if (lines.join() === "self") return "The bot restarts itself";
    // All of it, as it is: this is what gets approved.
    return <code className="block rounded-xl bg-black/20 px-3 py-2 font-mono text-[0.8125rem] leading-[1.6] whitespace-pre-wrap wrap-anywhere">{lines.join("\n")}</code>;
  }
  if (!isList(fact)) return lines[0];
  return (
    <ul className="list-disc space-y-0.5 ps-4.5">
      {lines.map((line, n) => (
        <li key={n}>{line}</li>
      ))}
    </ul>
  );
}

/** What you have to know before you say yes. */
export function ItemFacts({ item: { about } }: { item: WaitingItem }) {
  if (about.length === 0) return null;
  return (
    <dl className="space-y-2 text-[0.9375rem] leading-[1.45] wrap-anywhere">
      {about.map((fact) => (
        <div key={fact.what}>
          <dt className="text-[0.8125rem] opacity-75">{NAMES[fact.what]}</dt>
          <dd>
            <Lines fact={fact} />
          </dd>
        </div>
      ))}
    </dl>
  );
}
