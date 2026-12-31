import { Settings2 } from "lucide-react";
import { use, useEffect, useId, useRef, useState } from "react";
import type { ProjectAbout, ProjectResponse, RepoSummary } from "../../contract";
import { useChanging } from "../lib/changing";
import { askAgain } from "../lib/data";
import { LoginContext } from "../lib/login";
import { NoteContext } from "../lib/note";
import { whyNotSent } from "../lib/refused";
import { Drawer } from "./drawer";
import { Problem } from "./part";
import { Sheet, useSheet } from "./sheet";
import { Button } from "./ui/button";

/* What can be set about a project itself, on its own page. */

/** The bot takes no more either, see `MAX_LEN` in bot/engine/repo_desc.py. */
const DESCRIPTION_CHARS = 120;

function Describe({ repo: { name, description }, byHand, close }: { repo: RepoSummary; byHand: boolean; close(): void }) {
  const label = useId();
  const said = useId();
  const show = use(NoteContext);
  const field = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(byHand ? description : "");
  const { busy, problem, ask } = useChanging<ProjectResponse>(askAgain);
  useEffect(() => field.current?.focus(), []);
  const wanted = text.replace(/\s+/g, " ").trim();
  const same = wanted === (byHand ? description : "");
  const save = async () => {
    if (same) return close();
    if (!(await ask("description", (login) => login.setProject(name, { description: wanted })))) return;
    show({ text: wanted ? "The description is yours now" : "The description is the project's own again" });
    close();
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
        Description
      </label>
      <input
        ref={field}
        id={label}
        value={text}
        onChange={(event) => setText(event.target.value)}
        maxLength={DESCRIPTION_CHARS}
        placeholder={byHand ? undefined : description}
        autoComplete="off"
        enterKeyHint="done"
        aria-describedby={said}
        className="h-12 w-full rounded-xl bg-muted px-3.5 text-base placeholder:text-muted-foreground"
      />
      <p id={said} className="px-1 text-sm text-medium">
        One line. Leave it empty for what the project says of itself.
      </p>
      <div className="px-1 empty:hidden">
        <Problem>{problem?.text ?? null}</Problem>
      </div>
      <div className="flex gap-[0.5625rem] *:flex-1">
        <Button onClick={close}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={busy !== null}>
          {busy === null ? "Save" : "Saving"}
        </Button>
      </div>
    </form>
  );
}

/** Out of sight, or back. At once, because one tap takes it back. */
function Hide({ repo: { name, hidden } }: { repo: RepoSummary }) {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const { busy, problem, ask } = useChanging<ProjectResponse>(askAgain);
  const to = !hidden;
  const tap = async () => {
    if (!(await ask("hidden", (known) => known.setProject(name, { hidden: to })))) return;
    show({
      text: to ? `${name} is hidden` : `${name} is back`,
      undo: () =>
        void login?.setProject(name, { hidden }).finally(askAgain).then(
          () => show({ text: hidden ? `${name} is hidden` : `${name} is back` }),
          (error: unknown) => show({ text: whyNotSent(error) }),
        ),
    });
  };
  return (
    <div className="flex flex-col items-start gap-2">
      <p className="text-medium">{hidden ? "Hidden until work starts in it." : "Out of sight until work starts in it. Nothing is deleted."}</p>
      <Problem>{problem?.text ?? null}</Problem>
      <Button disabled={busy !== null} onClick={() => void tap()}>
        {hidden ? "Bring it back" : "Hide this project"}
      </Button>
    </div>
  );
}

export function ProjectDrawer({ repo, about }: { repo: RepoSummary; about: ProjectAbout }) {
  const { dialog, opened, open, close } = useSheet();
  return (
    <>
      <Drawer name="about" Icon={Settings2} title="About this project" side={repo.hidden ? "Hidden" : null}>
        <div className="space-y-5 px-4 pb-4 text-[0.9375rem] leading-[1.45]">
          <div className="flex flex-col items-start gap-2">
            <p className="text-medium">
              {about.by_hand ? "You wrote the description." : repo.description ? "The description comes from the project itself." : "It has no description yet."}
            </p>
            <Button aria-haspopup="dialog" onClick={open}>
              {about.by_hand ? "Change the description" : "Write a description"}
            </Button>
          </div>
          {about.can_hide || repo.hidden ? <Hide repo={repo} /> : <p className="text-medium">The bot itself runs from this project, so it can't be hidden.</p>}
        </div>
      </Drawer>
      <Sheet dialog={dialog} title="Description" line={repo.name} close={close}>
        {opened > 0 && <Describe key={opened} repo={repo} byHand={about.by_hand} close={close} />}
      </Sheet>
    </>
  );
}
