import { use, useId, useState } from "react";
import type { BotSettings, RepoSummary, ScheduleWhen, Weekday } from "../../contract";
import { FIELD } from "../components/form";
import { BackLink, useHasBack } from "../components/links";
import { Content, useScroll, useTitle } from "../components/page";
import { Choose, Problem } from "../components/part";
import { Button } from "../components/ui/button";
import { Switch } from "../components/ui/switch";
import { useChanging } from "../lib/changing";
import { useBotSettings, useData, useHome } from "../lib/data";
import { NoteContext } from "../lib/note";
import { byRecent } from "../lib/project";
import { closeTo, settingsHref } from "../lib/router";
import { DAYS, mayText, MOST_HOURS, otherClock, whenText } from "../lib/schedules";
import { cn } from "../lib/utils";

/** The bot takes no more than this. */
const MOST = 8_000;

const KINDS = [["at", "At a time"], ["every", "Every few hours"], ["once", "Once"]] as const;
type Kind = (typeof KINDS)[number][0];

const every = DAYS.map(([day]) => day);

/** Null while something is still to be picked. */
function whenOf(kind: Kind, at: string, days: readonly Weekday[], hours: string, once: string): ScheduleWhen | null {
  switch (kind) {
    case "at":
      return at && days.length > 0 ? { at, days: days.length === every.length ? [] : every.filter((day) => days.includes(day)) } : null;
    case "every": {
      const n = Number(hours);
      return Number.isInteger(n) && n >= 1 && n <= MOST_HOURS ? { every_secs: n * 3600 } : null;
    }
    case "once":
      return once ? { once } : null;
  }
}

function Form({ now, repos, take }: { now: BotSettings; repos: readonly RepoSummary[]; take(now: BotSettings): void }) {
  const clock = otherClock(now.quiet.zone, useData().now());
  const show = use(NoteContext);
  const id = useId();
  const [repo, setRepo] = useState("");
  const [text, setText] = useState("");
  const [kind, setKind] = useState<Kind>("at");
  const [at, setAt] = useState("08:00");
  const [days, setDays] = useState<readonly Weekday[]>(every);
  const [hours, setHours] = useState("6");
  const [once, setOnce] = useState("");
  const [change_files, setChange] = useState(false);
  const { busy, problem, ask } = useChanging(take);
  const when = whenOf(kind, at, days, hours, once);
  const wanted = when && repo && text.trim() ? { repo, text: text.trim(), when, change_files } : null;
  const place = JSON.stringify(wanted);
  const waits = busy !== null;
  const label = "px-1 pb-1.5 font-semibold";
  const add = async () => {
    // Something else in it is another schedule, and the same one once more is the same tap.
    if (!wanted || waits || !(await ask(place, (login, tap) => login.addSchedule({ id: tap, ...wanted })))) return;
    show({ text: `Added. ${whenText(wanted.when)}` });
    closeTo(settingsHref());
  };
  return (
    <form
      className="flex flex-col gap-6 px-4 pt-3"
      onSubmit={(event) => {
        event.preventDefault();
        void add();
      }}
    >
      <div className="flex flex-col">
        <label htmlFor={`${id}repo`} className={label}>
          Project
        </label>
        <select id={`${id}repo`} required value={repo} onChange={(event) => setRepo(event.target.value)} className={`${FIELD} border-e-14 border-transparent`}>
          <option value="" disabled>
            Pick one
          </option>
          {byRecent(repos).map(({ name, hidden }) => (
            <option key={name} value={name}>
              {hidden ? `${name} (hidden)` : name}
            </option>
          ))}
        </select>
      </div>
      <div className="flex flex-col">
        <label htmlFor={`${id}text`} className={label}>
          What has to happen
        </label>
        <textarea
          id={`${id}text`}
          required
          rows={4}
          maxLength={MOST}
          value={text}
          onChange={(event) => setText(event.target.value)}
          aria-describedby={`${id}how`}
          className={`${FIELD} field-sizing-content max-h-96 min-h-28 resize-none py-3 leading-[1.45]`}
        />
        <p id={`${id}how`} className="px-1 pt-1.5 text-sm text-medium">
          Write it like a message to a new session. Every run starts with only this.
        </p>
      </div>
      <fieldset className="flex min-w-0 flex-col gap-3">
        <legend className={label}>When</legend>
        <Choose<Kind> label="Kind of moment" options={KINDS} chosen={kind} disabled={waits} pick={setKind} />
        {kind === "at" && (
          <>
            <input type="time" required aria-label="Time" value={at} onChange={(event) => setAt(event.target.value)} className={`${FIELD} tabular-nums`} />
            <div role="group" aria-label="Days" className="flex gap-1.5">
              {DAYS.map(([day, name]) => {
                const on = days.includes(day);
                return (
                  <Button
                    key={day}
                    aria-label={name}
                    aria-pressed={on}
                    onClick={() => setDays(on ? days.filter((one) => one !== day) : [...days, day])}
                    className={cn("min-w-0 flex-1 px-0", on && "bg-foreground text-background hover:bg-foreground")}
                  >
                    {name.slice(0, 2)}
                  </Button>
                );
              })}
            </div>
            {days.length === 0 && <p className="px-1 text-sm text-medium">Pick at least one day.</p>}
          </>
        )}
        {kind === "every" && (
          <label className="flex items-center gap-3 px-1">
            Every
            <input
              type="number"
              required
              inputMode="numeric"
              min={1}
              max={MOST_HOURS}
              step={1}
              value={hours}
              onChange={(event) => setHours(event.target.value)}
              className={`${FIELD} max-w-24 tabular-nums`}
            />
            hours
          </label>
        )}
        {kind === "once" && (
          <input type="datetime-local" required aria-label="Day and time" value={once} onChange={(event) => setOnce(event.target.value)} className={`${FIELD} tabular-nums`} />
        )}
        {clock !== null && kind !== "every" && <p className="px-1 text-sm text-medium">By the clock in {clock}.</p>}
      </fieldset>
      <div className="flex items-start gap-3 px-1">
        <div className="min-w-0 flex-1">
          <p className="font-semibold">It may change files</p>
          <p className="text-sm text-medium">Off, it can read and look things up. On, it works like a session that builds.</p>
        </div>
        <Switch label="It may change files" on={change_files} disabled={waits} onTurn={setChange} />
      </div>
      <div className="flex flex-col gap-3">
        <p role="status" className="rounded-panel bg-card p-4 font-medium wrap-anywhere empty:hidden">
          {wanted && `${whenText(wanted.when)} in ${repo}. ${mayText(change_files)}`}
        </p>
        <div className="px-1 empty:hidden">
          <Problem>{problem?.place === place ? problem.text : null}</Problem>
        </div>
        <Button type="submit" variant="primary" disabled={waits || !wanted}>
          {waits ? "Adding" : "Add this schedule"}
        </Button>
      </div>
    </form>
  );
}

/** Has the bot do something by the clock. */
export function NewScheduleScreen() {
  const [loaded, take] = useBotSettings();
  const home = useHome();
  const back = useHasBack();
  useTitle("Add a schedule");
  useScroll(loaded.state === "ready");
  return (
    <main className="mx-auto max-w-2xl pb-10">
      <header
        className={cn("z-10 flex min-h-16 items-center gap-2 bg-background py-2.5 pe-4 tall:sticky tall:top-0", back ? "ps-1" : "ps-5")}
      >
        <BackLink />
        <h1 className="text-[1.03125rem] font-semibold tracking-[-0.02em]">Add a schedule</h1>
      </header>
      <Content loaded={loaded}>
        {(now) => <Content loaded={home}>{({ repos }) => <Form now={now} repos={repos} take={take} />}</Content>}
      </Content>
    </main>
  );
}
