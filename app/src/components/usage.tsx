import { CircleAlert } from "lucide-react";
import type { Usage } from "../../contract";
import { ago } from "../lib/format";
import { cn } from "../lib/utils";
import { Progress } from "./ui/progress";

const PROBLEM: Record<Exclude<Usage["state"], "ok">, string> = {
  signed_out: "Signed out",
  expired: "Sign-in expired",
  error: "Could not be read",
};

/** What is wrong with an account, or null. */
export const usageProblem = ({ state }: Usage): string | null => (state === "ok" ? null : PROBLEM[state]);

function Limit({ label, pct, resets, now }: { label: string; pct: number | null; resets: number | null; now: number }) {
  return (
    <div className="space-y-1.5">
      <div className="flex justify-between gap-3 text-sm">
        <span>
          {label}
          {resets !== null && (
            <span className="text-muted-foreground">
              {/* Old figures can be from before the reset. */}
              {resets < now ? " reset " : " resets "}
              {ago(resets, now)}
            </span>
          )}
        </span>
        <span className="tabular-nums">{pct === null ? "unknown" : `${Math.round(pct)}%`}</span>
      </div>
      {pct !== null && <Progress value={pct} label={label} />}
    </div>
  );
}

/** Every limit of one account, and what is wrong with the figures. */
export function UsageAccount({ usage, now, className }: { usage: Usage; now: number; className?: string }) {
  const problem = usageProblem(usage);
  return (
    <div className={cn("space-y-3", className)}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h3 className="font-semibold">{usage.label}</h3>
        {problem && (
          <span className="inline-flex items-center gap-1 text-sm text-critical-ink">
            <CircleAlert aria-hidden className="size-4" />
            {problem}
          </span>
        )}
        {usage.stale && usage.fetched_at !== null && (
          <span className="text-sm text-muted-foreground">figures from {ago(usage.fetched_at, now)}</span>
        )}
      </div>
      {usage.session_pct !== null && (
        <Limit label="Session" pct={usage.session_pct} resets={usage.session_resets_at} now={now} />
      )}
      <Limit label="Week" pct={usage.week_pct} resets={usage.week_resets_at} now={now} />
      {usage.scoped.map(({ name, pct, resets_at }) => (
        <Limit key={name} label={name} pct={pct} resets={resets_at} now={now} />
      ))}
    </div>
  );
}

/** The fullest week among accounts that work: the one figure for a headline. */
export function fullestWeek(usage: readonly Usage[]): number | null {
  const weeks = usage.filter((u) => u.state === "ok" && u.week_pct !== null).map((u) => u.week_pct!);
  return weeks.length > 0 ? Math.max(...weeks) : null;
}
