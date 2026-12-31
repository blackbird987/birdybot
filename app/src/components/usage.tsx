import type { Usage } from "../../contract";
import { ago, MINUTE, since } from "../lib/format";
import { accountsHref } from "../lib/router";
import { statusOf, StatusIcon } from "./status";

const PROBLEM: Record<Exclude<Usage["state"], "ok">, string> = {
  signed_out: "Signed out",
  expired: "New figures after its next task",
  error: "Could not be read",
};

/** Older than this and it is worth saying of when the figures are. */
const OLD = 30 * MINUTE;

interface LimitProps {
  label: string;
  pct: number | null;
  resets: number | null;
  now: number;
  /** How much of the week was over, which has a mark on the bar. */
  gone?: number | null;
}

function Limit({ label, pct, resets, now, gone = null }: LimitProps) {
  return (
    <div>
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
      {pct !== null && (
        <div
          role="meter"
          aria-label={label}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(pct)}
          className="relative mt-1.5 h-1.5 rounded-full bg-white/8"
        >
          {/* One colour however full: the colours say how a session stands. */}
          <div className="h-full rounded-full bg-medium" style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
          {gone !== null && (
            <div
              aria-hidden
              className="absolute -top-1 h-3.5 w-0.5 -translate-x-1/2 rounded-full bg-foreground ring-2 ring-card"
              style={{ left: `${gone}%` }}
            />
          )}
        </div>
      )}
    </div>
  );
}

/** Every limit of one account, and what is wrong with the figures. */
export function UsageAccount({ usage, now }: { usage: Usage; now: number }) {
  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h3 className="font-semibold">{usage.label}</h3>
        {usage.state !== "ok" && (
          <span className="inline-flex items-center gap-1.5 text-sm text-medium">
            <StatusIcon status={statusOf("failed")} hidden className="size-4" />
            {PROBLEM[usage.state]}
          </span>
        )}
        {usage.state === "signed_out" && (
          <a href={accountsHref()} className="-my-2 inline-flex min-h-11 items-center text-sm font-medium underline underline-offset-4">
            Sign in again
          </a>
        )}
        {usage.fetched_at !== null && (usage.stale || now - usage.fetched_at > OLD) && (
          <span className="text-sm text-muted-foreground">measured {since(usage.fetched_at, now)}</span>
        )}
      </div>
      {usage.session_pct !== null && (
        <Limit label="Session" pct={usage.session_pct} resets={usage.session_resets_at} now={now} />
      )}
      <Limit label="Week" pct={usage.week_pct} resets={usage.week_resets_at} now={now} gone={usage.week_gone} />
      {(usage.forecast !== null || usage.week_gone !== null) && (
        <p className="text-sm text-medium">
          {usage.forecast}
          {usage.week_gone !== null && (
            <span className="text-muted-foreground"> The mark is how far the week is: {Math.round(usage.week_gone)}%.</span>
          )}
        </p>
      )}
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
