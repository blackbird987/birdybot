import { Check, CircleDashed, type LucideIcon, X } from "lucide-react";
import type { LiveTone } from "../../../contract";
import { cn } from "../../lib/utils";

/*
 * How a project says a result stands. In grey, unlike components/status.tsx:
 * the colours there say how a session stands and what waits for you, and a
 * result does neither.
 */
const TONES: Record<LiveTone, { Icon: LucideIcon; word: string }> = {
  ok: { Icon: Check, word: "OK" },
  problem: { Icon: X, word: "Problem" },
  off: { Icon: CircleDashed, word: "Off" },
};

/** `hidden` where the project's own word stands next to it. */
export function ToneIcon({ tone, hidden, className }: { tone: LiveTone; hidden?: boolean; className?: string }) {
  const { Icon, word } = TONES[tone];
  return (
    <Icon
      {...(hidden ? { "aria-hidden": true } : { role: "img", "aria-label": word })}
      strokeWidth={2.4}
      className={cn("size-[1.1875rem] shrink-0", tone === "problem" ? "text-foreground" : "text-muted-foreground", className)}
    />
  );
}
