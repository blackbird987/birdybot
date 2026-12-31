import { type ReactNode, useEffect, useState } from "react";
import { useData } from "../lib/data";
import { MINUTE } from "../lib/format";

/* What the pages about devices and accounts are made of. */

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
export const Part = ({ title, line, children }: { title: string; line: ReactNode; children?: ReactNode }) => (
  <li className="flex flex-col gap-3 p-4">
    <div>
      <h3 className="font-semibold">{title}</h3>
      <p className="text-[0.9375rem] text-medium">{line}</p>
    </div>
    {children}
  </li>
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
