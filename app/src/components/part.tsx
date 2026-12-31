import { ChevronRight } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { useData } from "../lib/data";
import { MINUTE } from "../lib/format";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/* What the pages about the bot itself are made of. */

const Mono = ({ children }: { children: string }) => <code className="font-mono text-[0.9em] text-foreground">{children}</code>;

/** What the bot says is also meant for Discord, with `code` between backticks. */
export const Said = ({ text }: { text: string }) => text.split("`").map((part, i) => (i % 2 ? <Mono key={i}>{part}</Mono> : part));

export const Problem = ({ children }: { children: string | null }) =>
  children && (
    <p role="alert" className="text-[0.9375rem] font-medium wrap-anywhere">
      <Said text={children} />
    </p>
  );

/** One thing on a panel: what it is called, what there is to know, and what to do with it. */
export const Part = ({ title, line, side, children }: { title: string; line: ReactNode; side?: ReactNode; children?: ReactNode }) => (
  <li className="flex flex-col gap-3 p-4">
    <div className="flex items-start gap-3">
      <div className="min-w-0 flex-1 wrap-anywhere">
        <h3 className="font-semibold">{title}</h3>
        <p className="text-[0.9375rem] text-medium">{line}</p>
      </div>
      {side}
    </div>
    {children}
  </li>
);

interface ChooseProps<T> {
  label: string;
  options: readonly (readonly [value: T, name: string])[];
  chosen: T;
  disabled: boolean;
  /** Also for the one that is chosen already. */
  pick(value: T): void;
}

/** One of a few, at the tap. */
export const Choose = <T extends string | number>({ label, options, chosen, disabled, pick }: ChooseProps<T>) => (
  <div role="group" aria-label={label} className="flex flex-wrap gap-2">
    {options.map(([value, name]) => (
      <Button
        key={value}
        aria-pressed={value === chosen}
        disabled={disabled}
        onClick={() => pick(value)}
        className={cn(value === chosen && "bg-foreground text-background hover:bg-foreground disabled:opacity-100")}
      >
        {name}
      </Button>
    ))}
  </div>
);

/** The same as a way to a page that has more. */
export const LeadsOn = ({ href, title, line }: { href: string; title: string; line: ReactNode }) => (
  <a href={href} className="flex min-h-14 items-center gap-3 p-4 hover:bg-muted">
    <span className="min-w-0 flex-1">
      <span className="block font-semibold">{title}</span>
      <span className="block text-[0.9375rem] text-medium">{line}</span>
    </span>
    <ChevronRight aria-hidden className="size-5 shrink-0 text-muted-foreground" />
  </a>
);

/** The seconds that are left until then, counting down. */
export function useLeft(until: number): number {
  const { now } = useData();
  const read = () => Math.max(0, Math.ceil(until - now()));
  const [left, setLeft] = useState(read);
  const over = left === 0;
  useEffect(() => {
    if (over) return;
    const timer = window.setInterval(() => setLeft(Math.max(0, Math.ceil(until - now()))), 1000);
    return () => window.clearInterval(timer);
  }, [until, now, over]);
  return left;
}

/** How long that still is, after what stops then. */
export const TimeLeft = ({ before, left }: { before: string; left: number }) => (
  <p role="timer" className="text-sm text-muted-foreground tabular-nums">
    {before} {Math.floor(left / MINUTE)}:{String(left % MINUTE).padStart(2, "0")}
  </p>
);
