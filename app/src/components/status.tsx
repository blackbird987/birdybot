import {
  AlarmClock,
  Ban,
  Bell,
  Circle,
  CircleDashed,
  CircleHelp,
  CirclePause,
  Clock,
  CornerUpRight,
  Download,
  Gauge,
  GitMerge,
  Hand,
  Hourglass,
  Info,
  KeyRound,
  LifeBuoy,
  ListChecks,
  Lock,
  type LucideIcon,
  Monitor,
  Pause,
  Rocket,
  RotateCcw,
  ShieldAlert,
  Unplug,
  UserX,
} from "lucide-react";
import type { ReactNode } from "react";
import type { FamilySummary } from "../../contract";
import { type ContentItem, GAP_TEXT, isRunOver, type RunItem, type ViewItem } from "../lib/fold";
import { duration } from "../lib/format";
import { cn } from "../lib/utils";
import { isWaitingKind, waitingLabel, type WaitingKind } from "../lib/waiting";

/*
 * The one place that says how something stands. Each colour has one meaning,
 * and nothing is said by colour alone: every tone has its own shape, and the
 * name of the state is there for who cannot see it.
 */

/** `quiet` is for what asks for nothing and has no colour of its own. */
export type Tone = "need" | "run" | "turn" | "done" | "fail" | "quiet";

export interface Status {
  tone: Tone;
  label: string;
  /** What is drawn for a quiet one, and inside the circle of one that needs you. */
  Icon?: LucideIcon;
}

const RUNNING: Status = { tone: "run", label: "Running" };
const DONE: Status = { tone: "done", label: "Done" };
const STATES: Record<string, Status> = {
  queued: { tone: "quiet", label: "Queued", Icon: Clock },
  running: RUNNING,
  started: RUNNING,
  recovered: { tone: "run", label: "Running again" },
  stalled: { tone: "quiet", label: "Gone quiet", Icon: CirclePause },
  waiting: { tone: "need", label: "Needs you" },
  your_turn: { tone: "turn", label: "Your turn" },
  // Not `waiting`, which waits for the owner. This one goes on by itself.
  resting: { tone: "quiet", label: "Waiting", Icon: Hourglass },
  snoozed: { tone: "quiet", label: "Snoozed", Icon: AlarmClock },
  finished: DONE,
  completed: DONE,
  asking: { tone: "done", label: "Asked a question" },
  failed: { tone: "fail", label: "Failed" },
  killed: { tone: "quiet", label: "Stopped", Icon: Ban },
  steered: { tone: "quiet", label: "Steered", Icon: CornerUpRight },
  interrupted: { tone: "quiet", label: "Interrupted", Icon: Unplug },
  unanswered: { tone: "quiet", label: "No answer", Icon: CircleDashed },
  closed: { tone: "quiet", label: "Closed", Icon: Lock },
  unknown: { tone: "quiet", label: "No record", Icon: CircleDashed },
};

/** Of a thread, a run or a live session. An unknown one shows by its own name. */
export const statusOf = (state: string): Status =>
  (Object.hasOwn(STATES, state) ? STATES[state] : undefined) ?? { tone: "quiet", label: state, Icon: CircleHelp };

const KINDS: Record<WaitingKind, Omit<Status, "label">> = {
  secret_request: { tone: "need", Icon: KeyRound },
  update_ready: { tone: "need", Icon: Download },
  peer_run_once: { tone: "need", Icon: Monitor },
  deploy: { tone: "need", Icon: Rocket },
  account: { tone: "need", Icon: UserX },
  notice_ask: { tone: "need", Icon: ShieldAlert },
  notice_wrong: { tone: "fail" },
  notice_news: { tone: "quiet", Icon: Info },
  start_pick: { tone: "need", Icon: Gauge },
  choice_pick: { tone: "need", Icon: ListChecks },
  question: { tone: "need" },
  chain_paused: { tone: "need", Icon: Pause },
  resume_parent: { tone: "need", Icon: RotateCcw },
  merge_failed: { tone: "fail" },
  merge_held: { tone: "need", Icon: Hand },
  failed_run: { tone: "fail" },
  manual_recovery: { tone: "need", Icon: LifeBuoy },
  ready_to_merge: { tone: "need", Icon: GitMerge },
  late_wait: { tone: "turn" },
  owner_wait: { tone: "turn" },
  open_items: { tone: "turn" },
  decided_away: { tone: "turn" },
  your_turn: { tone: "turn" },
};

/** Of something that waits. A kind this app does not know gets a neutral bell. */
export function waitingStatus(kind: string): Status {
  const label = waitingLabel(kind);
  return isWaitingKind(kind) ? { ...KINDS[kind], label } : { tone: "quiet", label, Icon: Bell };
}

/** Of a family: the most pressing thing any member is in. */
export function familyStatus({ counts }: FamilySummary): Status {
  if (counts.needs_you > 0) return statusOf("waiting");
  if (counts.running > 0) return RUNNING;
  if (counts.your_turn > 0) return statusOf("your_turn");
  if (counts.failed > 0) return statusOf("failed");
  if (counts.resting > 0) return statusOf("resting");
  return counts.snoozed > 0 ? statusOf("snoozed") : DONE;
}

const QUESTION = <path d="M9.3 9.4a2.8 2.8 0 1 1 5 1.8c-.9.9-2.2 1.3-2.2 2.7M12.1 17.2v.1" strokeWidth={2.3} />;

function draw({ tone, Icon }: Status): ReactNode {
  switch (tone) {
    case "need":
      return (
        <>
          <circle cx={12} cy={12} r={10} className="fill-need stroke-none" />
          <g className="stroke-need-ink text-need-ink">
            {Icon ? <Icon x={5.75} y={5.75} size={12.5} strokeWidth={2.6} /> : QUESTION}
          </g>
        </>
      );
    case "run":
      return (
        <g className="stroke-run" strokeWidth={3}>
          <circle cx={12} cy={12} r={8.6} strokeOpacity={0.22} />
          <path d="M12 3.4a8.6 8.6 0 0 1 8.3 6.2" />
        </g>
      );
    case "turn":
      return (
        <>
          <circle cx={12} cy={12} r={8.6} className="stroke-turn" strokeWidth={2.2} />
          <circle cx={12} cy={12} r={4} className="fill-turn" />
        </>
      );
    case "done":
      return <path d="M5.5 12.5l4.2 4.2L18.5 8" className="stroke-done" strokeWidth={2.4} />;
    case "fail":
      return (
        <>
          <circle cx={12} cy={12} r={10} className="fill-fail" />
          <path d="M8.8 8.8l6.4 6.4M15.2 8.8l-6.4 6.4" className="stroke-fail-ink" strokeWidth={2.4} />
        </>
      );
    case "quiet": {
      const Drawn = Icon ?? Circle;
      return <Drawn x={1} y={1} size={22} strokeWidth={2} className="text-muted-foreground" />;
    }
  }
}

/** `hidden` where the same words stand next to it. */
export function StatusIcon({ status, hidden, className }: { status: Status; hidden?: boolean; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={cn("size-[1.375rem] shrink-0", className)}
      {...(hidden ? { "aria-hidden": true } : { role: "img", "aria-label": status.label })}
    >
      {draw(status)}
    </svg>
  );
}

/** Icon and word. Also for a count: `2 running`. */
export function StatusWord({ status, children }: { status: Status; children?: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <StatusIcon status={status} hidden className="size-4" />
      {children ?? status.label}
    </span>
  );
}

/** One run in one line: `Done in 3m 00s`, `Failed after 6m 12s, went quiet once`. */
export function runText(run: RunItem): string {
  const { label } = statusOf(run.state);
  const quiet =
    run.stalls === 0 || run.state === "stalled"
      ? ""
      : `, went quiet ${run.stalls === 1 ? "once" : `${run.stalls} times`}`;
  if (!isRunOver(run.state)) return (run.text || label) + quiet;
  if (run.startedAt === null || run.endedAt === null) return label + quiet;
  const word = run.state === "finished" ? "in" : "after";
  return `${label} ${word} ${duration(run.endedAt - run.startedAt)}${quiet}`;
}

/** What is worth one line and is not a message. */
export function lineText(item: Exclude<ViewItem, ContentItem>): string {
  switch (item.type) {
    case "run":
      return runText(item);
    case "tap":
      return `${item.actor === "guest" ? "A guest" : "You"} tapped ${item.label}${item.stale ? ", too late to count" : ""}`;
    case "gap":
      return GAP_TEXT;
    case "deleted":
      return "A message was deleted";
    case "line":
      return item.text;
    case "quiet":
      return item.checks.length === 1 ? "Checked, nothing new" : `Checked ${item.checks.length} times, nothing new`;
  }
}
