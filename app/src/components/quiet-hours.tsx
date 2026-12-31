import { useEffect, useState } from "react";
import type { QuietHours as Quiet, QuietTimes } from "../../contract";
import { type Changing, problemOf } from "../lib/changing";
import { useData } from "../lib/data";
import { clock, clockIn } from "../lib/format";
import { otherClock } from "../lib/schedules";
import { FIELD } from "./form";
import { Part, Problem } from "./part";
import { Button } from "./ui/button";
import { Switch } from "./ui/switch";

const PLACE = "quiet";
/** A time typed on a keyboard changes with every digit. */
const TYPING_MS = 1200;

const between = ({ start, end }: QuietTimes) => `${start} to ${end}`;

function Times({ times, disabled, set }: { times: QuietTimes; disabled: boolean; set(times: QuietTimes): Promise<void> }) {
  /** What was picked here and the bot does not have yet. */
  const [picked, setPicked] = useState<QuietTimes | null>(null);
  const shown = picked ?? times;
  const same = picked !== null && picked.start === picked.end;
  const send = () => {
    if (picked === null || same || disabled) return;
    const done = () => setPicked((now) => (now === picked ? null : now));
    if (between(picked) === between(times)) done();
    else void set(picked).finally(done);
  };
  // Once more when the bot is free again: a time picked meanwhile still has to go out.
  useEffect(() => {
    if (picked === null || disabled) return;
    const waits = window.setTimeout(send, TYPING_MS);
    return () => window.clearTimeout(waits);
    // Not on `times`: a page that asks again must not start the wait over.
  }, [picked, disabled]);
  const pick = (to: Partial<QuietTimes>) => {
    const wanted = { ...shown, ...to };
    // Empty while it is typed.
    if (wanted.start && wanted.end) setPicked(wanted);
  };
  const field = (name: string, at: keyof QuietTimes) => (
    <label className="flex flex-1 flex-col gap-1 text-sm text-medium">
      {name}
      <input
        type="time"
        required
        value={shown[at]}
        onChange={(event) => pick({ [at]: event.target.value })}
        onBlur={send}
        className={`${FIELD} tabular-nums`}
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
  const elsewhere = otherClock(zone, now);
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
      {elsewhere !== null && (
        <p className="text-[0.9375rem] text-medium">
          {on ? "These are times" : `They come back at ${between(times)}`} in {elsewhere}.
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
