import { Check, Copy, X } from "lucide-react";
import { useEffect, useState } from "react";
import { copyText } from "../lib/copy";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

const SHOWN = {
  idle: { Icon: Copy, label: "Copy" },
  copied: { Icon: Check, label: "Copied" },
  failed: { Icon: X, label: "Copy failed" },
} as const;

/**
 * `label`: what it copies, for a button that stands on its own. `whole`: the
 * same, for one that is only an icon in a row under a message.
 */
export function CopyButton({ text, label: own, whole }: { text: string; label?: string; whole?: string }) {
  const [state, setState] = useState<keyof typeof SHOWN>("idle");
  useEffect(() => {
    if (state === "idle") return;
    const timer = setTimeout(() => setState("idle"), 2500);
    return () => clearTimeout(timer);
  }, [state]);
  const { Icon, label } = SHOWN[state];
  return (
    <Button
      variant={own ? "soft" : whole ? "icon" : "ghost"}
      className={cn(
        whole && "-my-3 w-auto min-w-11 gap-1.5 text-[0.8125rem] [&>svg]:size-[1.125rem]",
        !own && !whole && "min-w-11 rounded-none px-3.5 text-[0.8125rem] text-muted-foreground focus-visible:-outline-offset-2",
      )}
      onClick={async () => setState((await copyText(text)) ? "copied" : "failed")}
    >
      <Icon aria-hidden />
      {/* The icon says it until there is something to tell. */}
      <span aria-live="polite" className={cn(state === "idle" && !own && "sr-only")}>
        {state === "idle" ? (own ?? whole ?? label) : label}
      </span>
    </Button>
  );
}
