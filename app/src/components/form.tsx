import { type ReactNode, useEffect, useRef } from "react";
import { Button } from "./ui/button";

/* What the forms are made of. */

/** At least 16 px: under that an iPhone zooms in on it. */
export const FIELD = "min-h-12 w-full rounded-xl bg-muted px-3.5 text-base text-foreground";

/** One of a few, or something to go along: a whole line to tap. */
export const Pick = ({ type, group, checked, onChange, children }: {
  type: "radio" | "checkbox";
  group?: string;
  checked: boolean;
  onChange(checked: boolean): void;
  children: ReactNode;
}) => (
  <label className="flex min-h-11 items-center gap-3 px-1">
    <input
      type={type}
      name={group}
      checked={checked}
      onChange={(event) => onChange(event.target.checked)}
      className="size-5 shrink-0 accent-foreground"
    />
    <span className="min-w-0 wrap-anywhere">{children}</span>
  </label>
);

/** Something to say yes to first: why, a way back, and going on. */
export function Sure({ children, back, on, going, busy, onBack, onGo }: {
  children: ReactNode;
  back: string;
  on: string;
  /** In place of `on` while it is being done. */
  going: string;
  busy: boolean;
  onBack(): void;
  onGo(): void;
}) {
  const way = useRef<HTMLButtonElement>(null);
  // What was tapped is gone. Not on the other one: Enter must not go through on its own.
  useEffect(() => way.current?.focus(), []);
  return (
    <div className="flex flex-col gap-3">
      <p role="alert" className="px-1 font-medium wrap-anywhere">
        {children}
      </p>
      <div className="flex gap-[0.5625rem] *:flex-1">
        <Button ref={way} disabled={busy} onClick={onBack}>
          {back}
        </Button>
        <Button variant="primary" disabled={busy} onClick={onGo}>
          {busy ? going : on}
        </Button>
      </div>
    </div>
  );
}
