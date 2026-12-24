import { Clock, X } from "lucide-react";
import type { ReactNode } from "react";
import type { LiveCard, LiveCardHead } from "../../../contract";
import { useData } from "../../lib/data";
import { cardAge, isStale, staleText } from "../../lib/live";
import { cn } from "../../lib/utils";
import { Panel, Section } from "../panel";
import { Blocks } from "./blocks";

/** Around results. Old ones are said to be old and dimmed, so they never look current. */
export function Aged({ card, children }: { card: LiveCardHead; children: ReactNode }) {
  const now = useData().now();
  const stale = isStale(card, now);
  return (
    <>
      {stale && (
        <p className="flex items-start gap-2 px-2 pb-1 text-sm text-medium">
          <Clock aria-hidden className="mt-0.5 size-4 shrink-0" />
          {staleText(card, now)}
        </p>
      )}
      <div className={cn("space-y-2", stale && "opacity-60")}>{children}</div>
    </>
  );
}

/** One file a project wrote: its name, how old it is, and what is in it. */
export function Card({ card, project }: { card: LiveCard; project: string }) {
  const now = useData().now();
  const { name, title, problem, blocks } = card;
  return (
    <Section title={title} side={<span className="text-end text-muted-foreground tabular-nums">{cardAge(card, now)}</span>}>
      {problem !== null && (
        <Broken title={`${blocks.length > 0 ? "Part of this" : "This"} result could not be read`} problems={[problem]} />
      )}
      {blocks.length > 0 && (
        <Aged card={card}>
          <Blocks blocks={blocks} around={{ project, card: name, title, whole: false }} />
        </Aged>
      )}
    </Section>
  );
}

/** Never silently missing. */
export const Broken = ({ title, problems }: { title: string; problems: readonly string[] }) => (
  <Panel className="flex items-start gap-[0.8125rem] bg-card px-4 py-3.5">
    <X aria-hidden strokeWidth={2.4} className="mt-0.5 size-[1.1875rem] shrink-0 text-medium" />
    <div className="min-w-0">
      <p className="font-semibold">{title}</p>
      {problems.map((problem) => (
        <p key={problem} className="text-sm text-muted-foreground wrap-anywhere">
          {problem}
        </p>
      ))}
    </div>
  </Panel>
);
