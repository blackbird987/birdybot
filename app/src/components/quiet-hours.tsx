import { useEffect, useRef, useState } from "react";
import type { QuietHours as Quiet, QuietTimes } from "../../contract";
import { type Changing, problemOf } from "../lib/changing";
import { useData } from "../lib/data";
import { clock, clockIn } from "../lib/format";
import { Part, Problem } from "./part";
import { Button } from "./ui/button";
import { Switch } from "./ui/switch";

const PLACE = "quiet";
/** A time typed on a keyboard changes with every digit. */
const TYPING_MS = 1200;

const between = ({ start, end }: QuietTimes) => `${start} to ${end}`;
/** `America/New_York` is New York to a person. */
const placeOf = (zone: string) => zone.slice(zone.lastIndexOf("/") + 1).replaceAll("_", " ");

function Times({ times, disabled, set }: { times: QuietTimes; disabled: boolean; set(times: QuietTimes): Promise<void> }) {
  /** What was picked here and the bot does not have yet. */
  const [picked, setPicked] = useState<QuietTimes | null>(null);
  const waits = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(waits.current), []);
  const shown = picked ?? times;
  const same = picked !== null && picked.start === picked.end;
  const send = (wanted: QuietTimes | null) => {
    window.clearTimeout(waits.current);
    if (wanted === null || wanted.start === wanted.end || disabled) return;
    if (between(wanted) === between(times)) return setPicked(null);
    void set(wanted).finally(() => setPicked(null));
  };
  const pick = (to: Partial<QuietTimes>) => {
    const wanted = { ...shown, ...to };
    // Empty while it is typed.
    if (!wanted.start || !wanted.end) return;
    setPicked(wanted);
    window.clearTimeout(waits.current);
    waits.current = window.setTimeout(() => send(wanted), TYPING_MS);
  };
  const field = (name: string, at: keyof QuietTimes) => (
    <label className="flex flex-1 flex-col gap-1 text-sm text-medium">
      {name}
      <input
        type="time"
        required
        value={shown[at]}
        onChange={(event) => pick({ [at]: event.target.value })}
        onBlur={() => send(picked)}
        className="h-12 w-full rounded-xl bg-muted px-3.5 text-base text-foreground tabular-nums"
      />
    </label>
  );
  return (
    <>
      <div className="flex gap-3">
        {field("From", "start")}
        {field("Until", "end")}
      </div>
      {same && <Problem>Pick two different times.</Problem>}
    </>
  );
}

/** When the bot leaves you alone. */
export function QuietHours({ quiet, changing }: { quiet: Quiet; changing: Changing }) {
  const now = useData().now();
  const { on, times, zone, usual, until, awake, away_min } = quiet;
  const { busy, ask } = changing;
  const there = clockIn(zone, now);
  return (
    <Part
      title="Quiet hours"
      line={
        on
          ? "No pings then. Sessions decide for themselves what can be undone and tell you afterwards, instead of asking."
          : "Off. You get pings at any hour, and sessions ask as always."
      }
      side={
        <Switch
          label="Quiet hours"
          on={on}
          busy={busy === PLACE}
          disabled={busy !== null}
          onTurn={(to) => void ask(PLACE, (login) => login.setQuiet({ to: to ? "on" : "off" }))}
        />
      }
    >
      {on && (
        <Times
          times={times}
          disabled={busy !== null}
          set={async (wanted) => {
            await ask("times", (login) => login.setQuiet(wanted));
          }}
        />
      )}
      <div role="status" className="text-[0.9375rem] font-medium empty:hidden">
        {until !== null && `They hold now, until ${clockIn(zone, until) ?? clock(until)}.`}
        {awake && `You were here just now, so they hold nothing until you are away for ${away_min} minutes.`}
      </div>
      {there !== null && there !== clock(now) && (
        <p className="text-[0.9375rem] text-medium">
          {on ? "These are times" : `They come back at ${between(times)}`} in {placeOf(zone)}, where it is {there} now.
        </p>
      )}
      <Problem>{problemOf(changing, PLACE) ?? problemOf(changing, "times")}</Problem>
      {usual && (
        <Button className="self-start" disabled={busy !== null} onClick={() => void ask("times", (login) => login.setQuiet({ to: "usual" }))}>
          Back to {between(usual)}
        </Button>
      )}
    </Part>
  );
}
