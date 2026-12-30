import { use, useEffect, useId, useRef, useState } from "react";
import { askAgain } from "../lib/data";
import { LoginContext, onlySample } from "../lib/login";
import { NoteContext } from "../lib/note";
import { newId } from "../lib/outbox";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { Button } from "./ui/button";

const NAME_CHARS = 80;
/** What the bot calls one without a title. Not a name to start from. */
const UNTITLED = "Untitled session";

const oneLine = (name: string): string => name.replace(/\s+/g, " ").trim();

/** Gives a session a name of your own, in the sheet of its menu. */
export function Rename({ id: thread, title, onDone, onCancel }: {
  id: string;
  title: string;
  onDone(): void;
  onCancel(): void;
}) {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const label = useId();
  const said = useId();
  const field = useRef<HTMLInputElement>(null);
  const [first] = useState(title === UNTITLED ? "" : title.slice(0, NAME_CHARS));
  const [name, setName] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  /** One the bot may have taken: the same name once more has to be the same tap. */
  const unsure = useRef<{ tap: string; name: string } | null>(null);
  useEffect(() => {
    field.current?.focus();
    field.current?.select();
  }, []);
  const wanted = oneLine(name);

  const save = async () => {
    if (busy || !wanted) return;
    // Not touched. Of a longer title only the start is in the field.
    if (wanted === oneLine(first)) return onCancel();
    const tap = unsure.current?.name === wanted ? unsure.current.tap : newId();
    setBusy(true);
    setProblem(null);
    try {
      if (!login) return onlySample();
      await login.rename(thread, tap, wanted).finally(askAgain);
      show({ text: `It is called ${wanted} now` });
      onDone();
    } catch (error) {
      const why = whyNotSent(error);
      unsure.current = why === UNKNOWN ? { tap, name: wanted } : null;
      setProblem(why);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <label htmlFor={label} className="px-1 font-semibold">
        Name
      </label>
      <input
        ref={field}
        id={label}
        value={name}
        onChange={(event) => setName(event.target.value)}
        required
        maxLength={NAME_CHARS}
        autoComplete="off"
        enterKeyHint="done"
        aria-describedby={said}
        className="h-12 w-full rounded-xl bg-muted px-3.5 text-base"
      />
      <p id={said} role={problem === null ? undefined : "alert"} className="px-1 text-sm text-medium">
        {problem ?? "The bot never changes a name of yours."}
      </p>
      <div className="flex gap-[0.5625rem] *:flex-1">
        <Button onClick={onCancel}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={busy || !wanted}>
          {busy ? "Saving" : "Save"}
        </Button>
      </div>
    </form>
  );
}
