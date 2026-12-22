import {
  Bell,
  CircleAlert,
  CircleHelp,
  CirclePause,
  Download,
  GitMerge,
  GitPullRequestClosed,
  Hand,
  KeyRound,
  LifeBuoy,
  ListChecks,
  ListTodo,
  type LucideIcon,
  MessageSquareReply,
  Monitor,
  Moon,
  Rocket,
  RotateCcw,
  UserX,
} from "lucide-react";
import type { WaitingKind } from "../lib/waiting";
import { cn } from "../lib/utils";

const ICONS: Record<WaitingKind, LucideIcon> = {
  secret_request: KeyRound,
  update_ready: Download,
  peer_run_once: Monitor,
  deploy: Rocket,
  account: UserX,
  choice_pick: ListChecks,
  question: CircleHelp,
  chain_paused: CirclePause,
  resume_parent: RotateCcw,
  merge_failed: GitPullRequestClosed,
  merge_held: Hand,
  failed_run: CircleAlert,
  manual_recovery: LifeBuoy,
  ready_to_merge: GitMerge,
  open_items: ListTodo,
  decided_away: Moon,
  your_turn: MessageSquareReply,
};
const BROKEN = new Set(["merge_failed", "failed_run", "manual_recovery", "account"]);

/** Always next to the kind in words, so it says nothing by itself. */
export function WaitingIcon({ kind, className }: { kind: string; className?: string }) {
  const Icon = Object.hasOwn(ICONS, kind) ? ICONS[kind as WaitingKind] : Bell;
  return (
    <Icon
      aria-hidden
      className={cn("size-4 shrink-0", BROKEN.has(kind) ? "text-critical-ink" : "text-warning-ink", className)}
    />
  );
}
