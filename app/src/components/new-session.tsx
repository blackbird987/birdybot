import { Plus } from "lucide-react";
import { useState } from "react";
import type { RepoSummary } from "../../contract";
import { byRecent, named } from "../lib/project";
import { addHref, newHref } from "../lib/router";
import { WHOLE_ROW } from "./links";
import { Empty, Panel } from "./panel";
import { ProjectMark } from "./project";
import { Sheet, useSheet } from "./sheet";
import { Button, buttonVariants } from "./ui/button";

function Projects({ repos, close }: { repos: readonly RepoSummary[]; close: () => void }) {
  const [text, setText] = useState("");
  const found = byRecent(named(repos, text));
  if (repos.length === 0) {
    return (
      <>
        <Empty>No projects yet</Empty>
        <AddOne close={close} />
      </>
    );
  }
  return (
    <form
      role="search"
      onSubmit={(event) => {
        event.preventDefault();
        const first = found[0];
        if (!first) return;
        close();
        window.location.hash = newHref(first.name);
      }}
    >
      <div className="sticky top-0 z-10 bg-sunken pb-2">
        {/* 16 px at least: under that an iPhone zooms in on it. */}
        <input
          type="search"
          value={text}
          onChange={(event) => setText(event.target.value)}
          aria-label="Search projects"
          placeholder="Search projects"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          enterKeyHint="go"
          className="min-h-11 w-full rounded-[0.8125rem] bg-muted px-4 text-base outline-foreground/45 placeholder:text-muted-foreground focus-visible:outline-1"
        />
      </div>
      <p role="status" className="px-2 py-3 text-[0.9375rem] text-medium empty:hidden">
        {found.length === 0 && "No project has that in its name"}
      </p>
      <Panel className="bg-card">
        <ul className="divided">
          {found.map(({ name, hidden }) => (
            <li key={name} className="relative flex min-h-14 items-center gap-3 px-4 py-2.5">
              <ProjectMark name={name} />
              <a href={newHref(name)} onClick={close} className={`min-w-0 flex-1 font-semibold wrap-anywhere ${WHOLE_ROW}`}>
                {name}
              </a>
              {hidden && <span className="text-sm text-muted-foreground">Hidden</span>}
            </li>
          ))}
        </ul>
      </Panel>
      <AddOne close={close} />
    </form>
  );
}

/** A project that is not in the list yet. */
const AddOne = ({ close }: { close: () => void }) => (
  <a href={addHref()} onClick={close} className={buttonVariants({ className: "mt-3 w-full" })}>
    Add a project
  </a>
);

/** From where every project is: first which one. `short`: where there is little room. */
export function NewSession({ repos, short = false }: { repos: readonly RepoSummary[]; short?: boolean }) {
  const sheet = useSheet();
  return (
    <>
      <Button
        variant="primary"
        aria-haspopup="dialog"
        aria-label={short ? "New session" : undefined}
        onClick={sheet.open}
        className="shrink-0"
      >
        <Plus aria-hidden />
        {short ? "New" : "New session"}
      </Button>
      <Sheet dialog={sheet.dialog} title="New session" line="In which project?" close={sheet.close}>
        {sheet.opened > 0 && <Projects key={sheet.opened} repos={repos} close={sheet.close} />}
      </Sheet>
    </>
  );
}

/** From a project's own page. */
export const NewSessionIn = ({ name }: { name: string }) => (
  <a href={newHref(name)} aria-label="New session" className={buttonVariants({ variant: "primary", className: "shrink-0" })}>
    <Plus aria-hidden />
    New
    <span className="-ms-1 hidden sm:inline">session</span>
  </a>
);
