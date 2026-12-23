import type { Usage } from "../../contract";
import { ago } from "../lib/format";
import { statusOf, StatusIcon } from "./status";

const PROBLEM: Record<Exclude<Usage["state"], "ok">, string> = {
  signed_out: "Signed out",
  expired: "Sign-in expired",
  error: "Could not be read",
};

function Limit({ label, pct, resets, now }: { label: string; pct: number | null; resets: number | null; now: number }) {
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
          className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-white/8"
        >
          {/* One colour however full: the colours say how a session stands. */}
          <div className="h-full rounded-full bg-medium" style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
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
