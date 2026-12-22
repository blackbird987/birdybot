import {
  Ban,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  CircleHelp,
  CirclePause,
  Clock,
  Hand,
  Lock,
  LoaderCircle,
  type LucideIcon,
} from "lucide-react";
import { type ContentItem, GAP_TEXT, isRunOver, type RunItem, type ViewItem } from "../lib/fold";
import { duration } from "../lib/format";
import { cn } from "../lib/utils";
import { Badge, type Tone } from "./ui/badge";

interface StateView {
  label: string;
  Icon: LucideIcon;
  tone: Tone;
}

const STATES: Record<string, StateView> = {
  queued: { label: "Queued", Icon: Clock, tone: "quiet" },
  running: { label: "Running", Icon: LoaderCircle, tone: "good" },
  started: { label: "Running", Icon: LoaderCircle, tone: "good" },
  recovered: { label: "Running again", Icon: LoaderCircle, tone: "good" },
  stalled: { label: "Gone quiet", Icon: CirclePause, tone: "warning" },
  waiting: { label: "Waits on you", Icon: Hand, tone: "warning" },
  finished: { label: "Done", Icon: CircleCheck, tone: "quiet" },
  completed: { label: "Done", Icon: CircleCheck, tone: "quiet" },
  failed: { label: "Failed", Icon: CircleAlert, tone: "critical" },
  killed: { label: "Stopped", Icon: Ban, tone: "quiet" },
  interrupted: { label: "Interrupted", Icon: CircleAlert, tone: "warning" },
  unanswered: { label: "No answer", Icon: CircleDashed, tone: "quiet" },
  closed: { label: "Closed", Icon: Lock, tone: "quiet" },
};

/** A state this app does not know shows by its own name. */
export const stateView = (state: string): StateView =>
  (Object.hasOwn(STATES, state) ? STATES[state] : undefined) ?? { label: state, Icon: CircleHelp, tone: "quiet" };

/** One run in one line: `Done in 3m 00s`, `Failed after 6m 12s, went quiet once`. */
export function runText(run: RunItem): string {
  const { label } = stateView(run.state);
  const quiet =
    run.stalls === 0 || run.state === "stalled"
      ? ""
      : `, went quiet ${run.stalls === 1 ? "once" : `${run.stalls} times`}`;
  if (!isRunOver(run.state)) return (run.text || label) + quiet;
  if (run.startedAt === null || run.endedAt === null) return label + quiet;
  const word = run.state === "finished" ? "in" : "after";
  return `${label} ${word} ${duration(run.endedAt - run.startedAt)}${quiet}`;
}

/** What is worth one line and is not a message. A tap leaves out who it was. */
export function lineText(item: Exclude<ViewItem, ContentItem>): string {
  switch (item.type) {
    case "run":
      return runText(item);
    case "tap":
      return `tapped ${item.label}${item.stale ? ", too late to count" : ""}`;
    case "gap":
      return GAP_TEXT;
    case "deleted":
      return "A message was deleted";
    case "line":
      return item.text;
  }
}

const INK: Record<Tone, string> = {
  quiet: "text-muted-foreground",
  good: "text-good-ink",
  warning: "text-warning-ink",
  critical: "text-critical-ink",
};

/** `label` is for where the picture fits but the name of the state does not. */
export function StateIcon({ state, label, className }: { state: string; label?: string; className?: string }) {
  const { Icon, tone, label: name } = stateView(state);
  const spins = Icon === LoaderCircle;
  return (
    <Icon
      role="img"
      aria-label={label ?? name}
      className={cn("size-4 shrink-0", INK[tone], spins && "animate-[spin_3s_linear_infinite]", className)}
    />
  );
}

export function StateBadge({ state }: { state: string }) {
  const { Icon, label, tone } = stateView(state);
  return (
    <Badge tone={tone}>
      <Icon aria-hidden />
      {label}
    </Badge>
  );
}
