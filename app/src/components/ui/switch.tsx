import { cn } from "../../lib/utils";

interface SwitchProps {
  /** What it turns on or off. */
  label: string;
  on: boolean;
  /** What it was turned to, until the bot has answered. */
  busy?: boolean;
  disabled?: boolean;
  onTurn(on: boolean): void;
}

/** On or off, at the tap. The way it stands says it too, not only the colour. */
export const Switch = ({ label, on, busy = false, disabled = false, onTurn }: SwitchProps) => (
  <button
    type="button"
    role="switch"
    aria-label={label}
    aria-checked={busy ? !on : on}
    aria-busy={busy}
    // Not while its own change is on its way: that would take the focus from it.
    disabled={disabled && !busy}
    onClick={() => busy || onTurn(!on)}
    className="group -my-2 -me-1 flex size-13 shrink-0 items-center justify-center rounded-xl disabled:opacity-50"
  >
    <span
      className={cn(
        "flex h-7 w-12 items-center rounded-full border p-0.75 transition-colors motion-reduce:transition-none",
        "border-medium bg-transparent group-aria-checked:border-foreground group-aria-checked:bg-foreground",
      )}
    >
      <span className="size-5 rounded-full bg-medium transition-transform group-aria-checked:translate-x-5 group-aria-checked:bg-background motion-reduce:transition-none" />
    </span>
  </button>
);
