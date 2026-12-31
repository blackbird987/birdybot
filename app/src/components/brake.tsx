import type { Brake as State } from "../../contract";
import { type Changing, problemOf } from "../lib/changing";
import { useData } from "../lib/data";
import { when } from "../lib/format";
import { Choose, Part, Problem } from "./part";
import { Button } from "./ui/button";

const KEPT = "kept";
const PLACE = "brake";

const listed = (things: readonly string[]) =>
  things.length < 2 ? (things[0] ?? "") : `${things.slice(0, -1).join(", ")} and ${things.at(-1)}`;

function standing({ standing, kept, lifts_at, waits }: State, now: number): string | null {
  const lifts = lifts_at === null ? "" : ` until ${when(lifts_at, now)}, or until less is used`;
  switch (standing) {
    case "holding":
      return waits.length > 0 ? `It holds now${lifts}: ${listed(waits)}.` : `It holds now${lifts}. Nothing waits for it.`;
    case "no_reading":
      return kept === 0 ? null : "There is no fresh figure of the week right now, so it holds nothing.";
    case "last_hours":
      return kept === 0 ? null : "The week starts again soon, so what is left of it may be used.";
    case "off":
    case "open":
      return null;
  }
}

/** The last part of the week, which nothing takes that starts by itself. */
export function Brake({ brake, changing }: { brake: State; changing: Changing }) {
  const now = useData().now();
  const { kept, choices, off_until, off_guess } = brake;
  const { busy, ask } = changing;
  const off = off_until !== null;
  const said = standing(brake, now);
  const turn = (to: "on" | "off") => void ask(PLACE, (login) => login.setBrake({ to }));
  return (
    <Part
      title="Kept for you each week"
      line={
        off
          ? `Off until ${when(off_until, now)}. What starts by itself may use the whole week.`
          : kept === 0
            ? "Nothing is kept. What starts by itself may use the whole week."
            : `From ${100 - kept}% of the week, what starts by itself waits. What you send or tap always goes on.`
      }
    >
      {off && off_guess && (
        <p className="text-[0.9375rem] text-medium">When the week starts again was not known, so that is seven days after you turned it off.</p>
      )}
      {said !== null && (
        <p role="status" className="text-[0.9375rem] font-medium">
          {said}
        </p>
      )}
      <Problem>{problemOf(changing, KEPT) ?? problemOf(changing, PLACE)}</Problem>
      {off ? (
        <Button className="self-start" disabled={busy !== null} onClick={() => turn("on")}>
          Keep {kept}% again
        </Button>
      ) : (
        <>
          <Choose
            label="How much is kept"
            options={choices.map((pct) => [pct, `${pct}%`])}
            chosen={kept}
            disabled={busy !== null && busy !== KEPT}
            pick={(pct) => void ask(KEPT, (login) => login.setBrake({ kept: pct }))}
          />
          {kept > 0 && (
            <Button variant="ghost" className="-ms-3 self-start" disabled={busy !== null} onClick={() => turn("off")}>
              Off until the week starts again
            </Button>
          )}
        </>
      )}
    </Part>
  );
}
