import { type RefObject, use, useId, useRef, useState } from "react";
import type { BotSettings, Nudge, OwnSchedule, ScheduleRequest } from "../../contract";
import { type Changing, problemOf } from "../lib/changing";
import { useData } from "../lib/data";
import { ago } from "../lib/format";
import { NoteContext } from "../lib/note";
import { newScheduleHref } from "../lib/router";
import { comingText, lastText, mayText, otherClock, whenText } from "../lib/schedules";
import { FIELD, Sure } from "./form";
import { FoldArrow, Unfold, useFold } from "./motion";
import { Panel } from "./panel";
import { LeadsOn, Part, Problem } from "./part";
import { StatusIcon, statusOf } from "./status";
import { Button } from "./ui/button";
import { Switch } from "./ui/switch";

/** For one that was meant for a moment that is over. */
function AnotherMoment({ busy, turnOn, close }: { busy: boolean; turnOn(once: string): void; close(): void }) {
  const [once, setOnce] = useState("");
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (once && !busy) turnOn(once);
      }}
    >
      <label className="flex flex-col gap-1 text-sm text-medium">
        When it has to run
        <input
          type="datetime-local"
          required
          autoFocus
          value={once}
          onChange={(event) => setOnce(event.target.value)}
          className={`${FIELD} tabular-nums`}
        />
      </label>
      <div className="flex gap-[0.5625rem] *:flex-1">
        <Button disabled={busy} onClick={close}>
          Leave it off
        </Button>
        <Button type="submit" variant="primary" disabled={busy || !once}>
          Turn it on
        </Button>
      </div>
    </form>
  );
}

function Schedule({ schedule, changing, away }: {
  schedule: OwnSchedule;
  changing: Changing;
  /** Where you are once it is deleted. */
  away: RefObject<HTMLDivElement | null>;
}) {
  const { id, name, text, repo, change_files, when, paused, running, over, last } = schedule;
  const now = useData().now();
  const show = use(NoteContext);
  const [open, toggle] = useFold(`schedule:${id}`);
  const [asking, setAsking] = useState<"moment" | "delete" | null>(null);
  const { busy, ask } = changing;
  const place = `schedule:${id}`;
  const isBusy = (action: ScheduleRequest["action"]) => busy === `${place}:${action}`;
  const tell = (action: ScheduleRequest["action"], once?: string) =>
    ask(`${place}:${action}`, (login, tap) => login.onSchedule(id, { id: tap, action, ...(once && { once }) }));
  const ran = lastText(schedule, now);
  const problem = (["pause", "resume", "run_now", "delete"] as const).map((action) => problemOf(changing, `${place}:${action}`)).find(Boolean) ?? null;
  return (
    <Part
      title={name}
      line={`${whenText(when)}, ${repo}`}
      side={
        <Switch
          label={name}
          on={!paused}
          busy={isBusy("pause") || isBusy("resume")}
          disabled={busy !== null}
          onTurn={(on) => {
            setAsking(on && over ? "moment" : null);
            if (!(on && over)) void tell(on ? "resume" : "pause");
          }}
        />
      }
    >
      <div className="space-y-1 text-[0.9375rem]">
        <p role="status" className="font-medium">
          {comingText(schedule, now)}
        </p>
        {last !== null && (
          <div className="flex gap-2 text-medium">
            {last.how !== null && <StatusIcon status={statusOf(last.how === "ok" ? "completed" : "failed")} hidden />}
            <div className="min-w-0 flex-1 wrap-anywhere">
              <p>{ran}</p>
              {last.said && <p className={open ? undefined : "line-clamp-2"}>{last.said}</p>}
            </div>
          </div>
        )}
      </div>
      {asking === "moment" && (
        <AnotherMoment
          busy={busy !== null}
          close={() => setAsking(null)}
          turnOn={(once) => void tell("resume", once).then((done) => done && setAsking(null))}
        />
      )}
      <Problem>{problem}</Problem>
      <button
        type="button"
        aria-expanded={open}
        aria-label={`More about ${name}`}
        onClick={toggle}
        className="-my-2 flex min-h-11 w-full items-center gap-2 text-start text-[0.9375rem] text-medium"
      >
        <span className="flex-1">{open ? "Less" : "What it does, run now, delete"}</span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <div className="flex flex-col gap-3">
            <p className="text-[0.9375rem] whitespace-pre-wrap wrap-anywhere">{text}</p>
            <p className="text-[0.9375rem] text-medium">{mayText(change_files)}</p>
            {asking === "delete" ? (
              <Sure
                back="Keep it"
                on="Delete it"
                going="Deleting"
                busy={busy !== null}
                onBack={() => setAsking(null)}
                onGo={() =>
                  void tell("delete").then((done) => {
                    if (!done) return;
                    show({ text: `Deleted: ${name}` });
                    away.current?.focus();
                  })
                }
              >
                Delete "{name}"? It does not run again.{running && " What runs now goes on."}
              </Sure>
            ) : (
              <div className="flex gap-[0.5625rem] *:flex-1">
                <Button disabled={busy !== null || running} onClick={() => void tell("run_now")}>
                  {running ? "It runs now" : isBusy("run_now") ? "Starting" : "Run now"}
                </Button>
                <Button disabled={busy !== null} onClick={() => setAsking("delete")}>
                  Delete
                </Button>
              </div>
            )}
          </div>
        </Unfold>
      )}
    </Part>
  );
}

/** What you let the bot do by itself. */
export function Schedules({ now: { schedules, quiet }, changing }: { now: BotSettings; changing: Changing }) {
  const now = useData().now();
  const list = useRef<HTMLDivElement>(null);
  const elsewhere = schedules.some(({ when }) => !("every_secs" in when)) ? otherClock(quiet.zone, now) : null;
  return (
    <div ref={list} tabIndex={-1} className="outline-none">
      <Panel className="divided bg-card">
        {schedules.length > 0 && (
          <ul className="divided">
            {schedules.map((schedule) => (
              <Schedule key={schedule.id} schedule={schedule} changing={changing} away={list} />
            ))}
          </ul>
        )}
        {elsewhere !== null && <p className="p-4 text-[0.9375rem] text-medium">These are times in {elsewhere}.</p>}
        <LeadsOn
          href={newScheduleHref()}
          title="Add a schedule"
          line={schedules.length > 0 ? "Something else to do by the clock." : "You have none yet. One does a task for you by the clock, and you read here what came of it."}
        />
      </Panel>
    </div>
  );
}

/** Only to be seen: they are in a file, and that wins. */
export function Nudges({ nudges }: { nudges: readonly Nudge[] }) {
  const now = useData().now();
  const [open, toggle] = useFold("nudges");
  const heading = useId();
  if (nudges.length === 0) return null;
  return (
    <Panel className="bg-card">
      <button type="button" aria-expanded={open} aria-describedby={heading} onClick={toggle} className="flex min-h-14 w-full items-center gap-3 p-4 text-start hover:bg-muted">
        <span className="min-w-0 flex-1">
          <span className="block font-semibold">{nudges.length} from a file on the PC</span>
          <span id={heading} className="block text-[0.9375rem] text-medium">
            They can only be changed in that file. Every start of the bot puts them back.
          </span>
        </span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <ul className="divided border-t">
            {nudges.map(({ id, text, repo, every_secs, next }) => (
              <li key={id} className="space-y-1 p-4 text-[0.9375rem]">
                <p className="text-medium">
                  {whenText({ every_secs })}, {repo}
                  {next !== null && `. Next run ${ago(next, now)}`}
                </p>
                <p className="whitespace-pre-wrap wrap-anywhere">{text}</p>
              </li>
            ))}
          </ul>
        </Unfold>
      )}
    </Panel>
  );
}
