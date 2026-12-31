import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/**
 * The reply the last answer suggests, over an empty text box. One tap puts it
 * in there, and it goes only when you send it.
 */
export function Suggestion({ text, take, putAway, className }: {
  text: string;
  take: () => void;
  putAway: () => void;
  className?: string | undefined;
}) {
  return (
    <div className={cn("flex items-start", className)}>
      <button
        type="button"
        aria-label={`Suggested reply: ${text}${/[.!?]$/.test(text) ? "" : "."} Puts it in the message field`}
        onClick={take}
        className="min-h-11 min-w-0 flex-1 rounded-xl py-2.5 text-start"
      >
        <span className="block text-base leading-6 text-medium wrap-anywhere">{text}</span>
        <span className="block text-[0.8125rem] text-muted-foreground">Suggested, tap to use it</span>
      </button>
      <Button variant="ghost" onClick={putAway} className="shrink-0">
        Write your own
      </Button>
    </div>
  );
}
