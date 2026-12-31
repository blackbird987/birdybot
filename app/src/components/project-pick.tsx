import { useState } from "react";
import type { RepoSummary } from "../../contract";
import { byRecent, named } from "../lib/project";
import { WHOLE_ROW } from "./links";
import { Panel } from "./panel";
import { ProjectMark } from "./project";

/** Which project, in a sheet. */
export function ProjectPick({ repos, pick }: { repos: readonly RepoSummary[]; pick: (name: string) => void }) {
  const [text, setText] = useState("");
  const found = byRecent(named(repos, text));
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (found[0]) pick(found[0].name);
      }}
    >
      <div className="sticky top-0 z-10 bg-sunken pb-2">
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
              <button type="button" onClick={() => pick(name)} className={`min-w-0 flex-1 text-start font-semibold wrap-anywhere ${WHOLE_ROW}`}>
                {name}
              </button>
              {hidden && <span className="text-sm text-muted-foreground">Hidden</span>}
            </li>
          ))}
        </ul>
      </Panel>
    </form>
  );
}
