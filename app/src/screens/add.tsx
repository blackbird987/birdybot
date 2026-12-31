import { ChevronRight, Folder, FolderPlus } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import type { AddProjectResponse, PickFolder, ProjectFolders } from "../../contract";
import { BackLink, useHasBack, WHOLE_ROW } from "../components/links";
import { Content, useScroll, useTitle } from "../components/page";
import { Empty, Panel, Section } from "../components/panel";
import { Problem } from "../components/part";
import { Sheet, useSheet } from "../components/sheet";
import { Button } from "../components/ui/button";
import { useChanging } from "../lib/changing";
import { askAgain, useData, useFolders } from "../lib/data";
import { since } from "../lib/format";
import { named } from "../lib/project";
import { replaceAddress, repoHref } from "../lib/router";
import { cn } from "../lib/utils";

const NAME_CHARS = 64;

/** What a folder is called, as far as a project can be called that. */
const nameFrom = (folder: string): string => folder.replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, NAME_CHARS);

/** One of a few, or something to go along: a whole line to tap. */
const Pick = ({ type, group, checked, onChange, children }: {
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
const Sure = ({ children, back, on, busy, onBack, onGo }: {
  children: ReactNode;
  back: string;
  on: string;
  busy: boolean;
  onBack(): void;
  onGo(): void;
}) => (
  <div className="flex flex-col gap-3">
    <p role="alert" className="px-1 font-medium wrap-anywhere">
      {children}
    </p>
    <div className="flex gap-[0.5625rem] *:flex-1">
      <Button disabled={busy} onClick={onBack}>
        {back}
      </Button>
      <Button variant="primary" disabled={busy} onClick={onGo}>
        {busy ? "Adding" : on}
      </Button>
    </div>
  </div>
);

/** `folder`: null for a new one. */
function Form({ folder, found: { roots, github }, stale }: { folder: PickFolder | null; found: ProjectFolders; stale(): void }) {
  const label = useId();
  const group = useId();
  const said = useId();
  const field = useRef<HTMLInputElement>(null);
  const [name, setName] = useState(() => (folder ? nameFrom(folder.name) : ""));
  const [root, setRoot] = useState(roots[0]?.id);
  const [there, setThere] = useState(false);
  /** GitHub is the one thing here that leaves the PC, so it is asked about once more. */
  const [asking, setAsking] = useState(false);
  const { busy, problem, ask } = useChanging<AddProjectResponse>(({ repo }) => {
    askAgain();
    replaceAddress(repoHref(repo), "forward");
  });
  useEffect(() => {
    if (!folder) field.current?.focus();
  }, [folder]);
  const wanted = name.trim();
  /** The name that was meant, although it is like one there is. */
  const [meant, setMeant] = useState<string | null>(null);
  const bodyOf = (sure: boolean) => ({
    name: wanted,
    ...(folder ? { folder: folder.id } : { root, ...(there && { github: true }) }),
    ...(sure && { similar_ok: true }),
  });
  const add = async (sure = meant === wanted) => {
    if (sure) setMeant(wanted);
    const body = bodyOf(sure);
    // Another name is another project, and the same one once more is the same tap.
    if (!(await ask(JSON.stringify(body), (login, id) => login.addProject({ id, ...body })))) setAsking(false);
  };
  /** Only of what the form asks for now. */
  const no = problem?.place === JSON.stringify(bodyOf(meant === wanted)) ? problem : null;
  const similar = no?.code === "similar";
  const waits = busy !== null;
  const change = (next: string) => {
    setName(next);
    setAsking(false);
  };
  const again = () => {
    setAsking(false);
    field.current?.focus();
    field.current?.select();
  };
  useEffect(() => {
    if (problem?.code === "stale") stale();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once for each no
  }, [problem]);

  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!wanted || waits || similar || asking) return;
        if (there && !folder) setAsking(true);
        else void add();
      }}
    >
      <label htmlFor={label} className="px-1 font-semibold">
        Name of the project
      </label>
      <input
        ref={field}
        id={label}
        value={name}
        onChange={(event) => change(event.target.value)}
        required
        maxLength={NAME_CHARS}
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        enterKeyHint="done"
        aria-describedby={said}
        className="h-12 w-full rounded-xl bg-muted px-3.5 text-base"
      />
      <p id={said} className="px-1 text-sm text-medium">
        {folder ? "Letters, digits, - and _. Nothing in the folder changes." : "Letters, digits, - and _. The folder gets the same name."}
      </p>
      {!folder && roots.length > 1 && (
        <fieldset>
          <legend className="px-1 pb-1 font-semibold">Where</legend>
          {roots.map(({ id, name: place }) => (
            <Pick key={id} type="radio" group={group} checked={id === root} onChange={() => setRoot(id)}>
              {place}
            </Pick>
          ))}
        </fieldset>
      )}
      {!folder && github && (
        <Pick
          type="checkbox"
          checked={there}
          onChange={(next) => {
            setThere(next);
            setAsking(false);
          }}
        >
          Also on GitHub, private
        </Pick>
      )}
      {similar ? (
        <Sure back="Another name" on="Add it anyway" busy={waits} onBack={again} onGo={() => void add(true)}>
          {no.text}
        </Sure>
      ) : asking ? (
        <Sure back="Not yet" on="Make both" busy={waits} onBack={() => setAsking(false)} onGo={() => void add()}>
          Makes a private repo on GitHub under your account.
        </Sure>
      ) : (
        <>
          <div className="px-1 empty:hidden">
            <Problem>{no?.text ?? null}</Problem>
          </div>
          <Button type="submit" variant="primary" disabled={waits || !wanted}>
            {waits ? "Adding" : folder ? "Add this project" : "Make the project"}
          </Button>
        </>
      )}
    </form>
  );
}

function FolderRow({ folder: { name, project, changed_at }, place, onPick }: { folder: PickFolder; place: string | null; onPick(): void }) {
  const now = useData().now();
  const line = [place, `changed ${since(changed_at, now)}`].filter(Boolean).join(", ");
  const title = "text-start font-semibold wrap-anywhere";
  return (
    <li className={cn("relative flex min-h-14 items-center gap-3 px-4 py-2.5", project !== null && "text-medium")}>
      <Folder aria-hidden className="size-5 shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        {project === null ? (
          <button type="button" aria-haspopup="dialog" onClick={onPick} className={cn(WHOLE_ROW, title)}>
            {name}
          </button>
        ) : (
          <a href={repoHref(project)} className={cn(WHOLE_ROW, title)}>
            {name}
          </a>
        )}
        <p className="text-sm text-muted-foreground wrap-anywhere">
          {project === null ? line : project === name ? "Is a project already" : `Is a project already: ${project}`}
        </p>
      </div>
      <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
    </li>
  );
}

function Folders({ found, refresh }: { found: ProjectFolders; refresh: () => void }) {
  const { roots, folders } = found;
  const [text, setText] = useState("");
  /** Null is a new one. */
  const [picked, setPicked] = useState<PickFolder | null>(null);
  const { dialog, opened, open, close } = useSheet();
  const pick = (folder: PickFolder | null) => {
    setPicked(folder);
    open();
  };
  const shown = named(folders, text);
  const placeOf = ({ root }: PickFolder) => (roots.length > 1 ? (roots.find(({ id }) => id === root)?.name ?? null) : null);
  if (roots.length === 0) {
    return (
      <div className="px-3 pt-[1.375rem]">
        <Empty>The bot knows no place for projects yet. Add the first one on the PC or in Discord.</Empty>
      </div>
    );
  }
  return (
    <>
      <Section title="A new one" side={null}>
        <Panel className="bg-card">
          <button type="button" aria-haspopup="dialog" onClick={() => pick(null)} className="flex min-h-14 w-full items-center gap-3 px-4 py-2.5 text-start hover:bg-muted">
            <FolderPlus aria-hidden className="size-5 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1">
              <span className="block font-semibold">Start with an empty folder</span>
              <span className="block text-sm text-muted-foreground wrap-anywhere">On the PC, in {roots.map((root) => root.name).join(" or ")}</span>
            </span>
            <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
          </button>
        </Panel>
      </Section>
      <Section title="Folders on the PC" count={folders.length}>
        <input
          type="search"
          value={text}
          onChange={(event) => setText(event.target.value)}
          aria-label="Search folders"
          placeholder="Search folders"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          className="min-h-11 w-full rounded-[0.8125rem] bg-muted px-4 text-base outline-foreground/45 placeholder:text-muted-foreground focus-visible:outline-1"
        />
        <p role="status" className="px-2 py-3 text-[0.9375rem] text-medium empty:hidden">
          {shown.length === 0 && (folders.length === 0 ? "There are no folders there yet" : "No folder has that in its name")}
        </p>
        <Panel className="bg-card">
          <ul className="divided">
            {shown.map((folder) => (
              <FolderRow key={folder.id} folder={folder} place={placeOf(folder)} onPick={() => pick(folder)} />
            ))}
          </ul>
        </Panel>
      </Section>
      <Sheet
        dialog={dialog}
        title={picked ? "Add a project" : "A new project"}
        line={picked ? `The folder ${picked.name}` : "An empty folder on the PC"}
        close={close}
      >
        {opened > 0 && <Form key={opened} folder={picked} found={found} stale={refresh} />}
      </Sheet>
    </>
  );
}

/** Makes a project of a folder that is there, or a new one. */
export function AddScreen() {
  const [loaded, refresh] = useFolders();
  const back = useHasBack();
  useTitle("Add a project");
  useScroll(loaded.state === "ready");
  return (
    <main className="mx-auto max-w-2xl pb-10">
      <header
        className={cn("z-10 flex min-h-16 items-center gap-2 bg-background py-2.5 pe-4 tall:sticky tall:top-0", back ? "ps-1" : "ps-5")}
      >
        <BackLink />
        <h1 className="text-[1.03125rem] font-semibold tracking-[-0.02em]">Add a project</h1>
      </header>
      <Content loaded={loaded}>{(found) => <Folders found={found} refresh={refresh} />}</Content>
    </main>
  );
}
