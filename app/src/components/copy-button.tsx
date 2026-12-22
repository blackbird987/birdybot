import { Check, Copy, X } from "lucide-react";
import { useEffect, useState } from "react";
import { copyText } from "../lib/copy";
import { Button } from "./ui/button";

const SHOWN = {
  idle: { Icon: Copy, label: "Copy" },
  copied: { Icon: Check, label: "Copied" },
  failed: { Icon: X, label: "Copy failed" },
} as const;

export function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<keyof typeof SHOWN>("idle");
  useEffect(() => {
    if (state === "idle") return;
    const timer = setTimeout(() => setState("idle"), 2500);
    return () => clearTimeout(timer);
  }, [state]);
  const { Icon, label } = SHOWN[state];
  return (
    <Button
      variant="ghost"
      className="text-xs text-muted-foreground"
      onClick={async () => setState((await copyText(text)) ? "copied" : "failed")}
    >
      <Icon aria-hidden />
      <span aria-live="polite">{label}</span>
    </Button>
  );
}
