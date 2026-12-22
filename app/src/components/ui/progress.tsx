import { cn } from "../../lib/utils";

/** A meter. The fill says how pressing it is, the words next to it say it too. */
export function Progress({ value, label, className }: { value: number; label: string; className?: string }) {
  const pct = Math.min(100, Math.max(0, value));
  const tone = pct >= 90 ? "text-critical" : pct >= 75 ? "text-warning" : "text-primary";
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
      className={cn("h-1.5 overflow-hidden rounded-full bg-current/20", tone, className)}
    >
      <div className="h-full rounded-full bg-current" style={{ width: `${pct}%` }} />
    </div>
  );
}
