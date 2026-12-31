import { ChevronRight } from "lucide-react";
import { useEffect, useState } from "react";
import type { HomeResponse, RepoSummary } from "../../contract";
import { useData, useLatest } from "../lib/data";
import { ago } from "../lib/format";
import { useKept, usePageMemory } from "../lib/pages";
import { byRecent, QUIET_AFTER } from "../lib/project";
import { addHref, repoHref } from "../lib/router";
import { entryOf } from "../lib/sessions";
import { createStorage } from "../lib/storage";
import { cn } from "../lib/utils";
import { EntryRows, Folded, rowOf } from "./entries";
import { WHOLE_ROW } from "./links";
import { More } from "./more";
import { FoldArrow, folding, Slide, Unfold, useFold } from "./motion";
import { Empty, Panel, Section } from "./panel";
import { ProjectMark } from "./project";
import { Row } from "./row";
import { Button } from "./ui/button";

const OPEN = "open-projects";
const ORDER = "projects-order";
/** More than a project shows by itself, so only one with a lot going on is cut off. */
const ROWS = 10;

const storage = createStorage();
function readOpen(): string[] {
  try {
    const names: unknown = JSON.parse(storage.read(OPEN) ?? "[]");
    return Array.isArray(names) ? names.filter((name) => typeof name === "string") : [];
  } catch {
    return [];
  }
}

/** Which ones are open, on this device and also after the app was closed. */
function useOpen(): [open: ReadonlySet<string>, toggle: (name: string) => void] {
  const [names, setNames] = useState(readOpen);
  const toggle = (name: string) => {
    const next = names.includes(name) ? names.filter((other) => other !== name) : [...names, name];
    storage.write(OPEN, next.length > 0 ? JSON.stringify(next) : null);
    folding(() => setNames(next));
  };
  return [new Set(names), toggle];
}

interface Order {
  /** The answer it was made from, or the last one that did not change it. */
  from: readonly RepoSummary[];
  main: string[];
  /** Quiet or hidden, behind one line. */
  rest: string[];
}

function orderOf({ generated_at: now, repos, resting, snoozed }: HomeResponse): Order {
  const later = new Set([...resting, ...snoozed].map((item) => item.repo));
  const isQuiet = ({ name, waiting, running, last_activity_at: last }: RepoSummary) =>
    waiting + running === 0 && !later.has(name) && now - (last ?? 0) > QUIET_AFTER;
  const sorted = byRecent(repos);
  const names = (some: readonly RepoSummary[]) => some.map((repo) => repo.name);
  return {
    from: repos,
    main: names(sorted.filter((repo) => !repo.hidden && !isQuiet(repo))),
    rest: names(sorted.filter((repo) => repo.hidden || isQuiet(repo))),
  };
}

/**
 * What something happened in last comes first. While a project is open nothing
 * changes place, and closing the last one moves nothing either: the first
 * answer after that does.
 */
function useOrder(home: HomeResponse, isOpen: (order: Order) => boolean): Order {
  const [kept, keep] = useKept<Order | null>(ORDER, null);
  if (kept?.from === home.repos) return kept;
  const next = kept && isOpen(kept) ? { ...kept, from: home.repos } : orderOf(home);
  keep(next);
  return next;
}

/** For the other side of the page: the next time the projects are looked at, they are in a new order. */
export function useNewOrder() {
  const { kept } = usePageMemory();
  useEffect(() => {
    kept.delete(ORDER);
  }, [kept]);
}

/** What Home knows about one project. When this changes, an open one asks for its sessions again. */
const newsOf = ({ waiting, running, resting, snoozed, pinned }: HomeResponse, repo: RepoSummary): string => {
  const own = <T extends { repo: string | null }>(items: readonly T[], what: (item: T) => unknown) =>
    items.filter((item) => item.repo === repo.name).map(what);
  return JSON.stringify([
    repo,
    own(waiting, (item) => [item.key, item.since]),
    own(running, (session) => [session.instance_id, session.state]),
    own(resting, (item) => item.id),
    own(snoozed, (item) => [item.key, item.until]),
    own(pinned, (thread) => thread.id),
  ]);
};

/** `news`: see `newsOf`. */
function Opened({ name, home, news }: { name: string; home: HomeResponse; news: string }) {
  const now = useData().now();
  const [loaded, askAgain] = useLatest(name, news);
  const pinned = new Set(home.pinned.filter((thread) => thread.repo === name).map((thread) => thread.id));
  const threads = loaded.state === "ready" ? (loaded.value?.threads ?? []).filter((thread) => !pinned.has(thread.id)) : [];
  const failed = loaded.state === "failed" || (loaded.state === "ready" && loaded.outdated);
  return (
    <div className="divided border-t">
      {loaded.state === "loading" && (
        <p role="status" className="late px-4 py-3 text-[0.9375rem] text-muted-foreground">
          Loading
        </p>
      )}
      {failed && (
        <div role="alert" className="flex items-center justify-between gap-3 py-1 ps-4 pe-2 text-[0.9375rem] text-medium">
          The newest could not be loaded.
          <Button variant="ghost" onClick={askAgain}>
            Try again
          </Button>
        </div>
      )}
      {threads.length > 0 && (
        <div>
          <More name={`latest:${name}`} items={threads} first={ROWS}>
            {(shown) => (
              <ul className="divided">
                {shown.map((thread) => (
                  <li key={thread.id}>
                    <Row {...rowOf(entryOf(home, thread), now)} place="latest" here={name} />
                  </li>
                ))}
              </ul>
            )}
          </More>
        </div>
      )}
      {loaded.state === "ready" && threads.length + pinned.size === 0 && (
        <p className="px-4 py-3 text-[0.9375rem] text-muted-foreground">No sessions yet</p>
      )}
      {pinned.size > 0 && <p className="px-4 py-3 text-sm text-muted-foreground">{pinned.size} pinned, above</p>}
      <a
        href={repoHref(name)}
        className="flex min-h-12 items-center gap-3 px-4 text-[0.9375rem] font-medium text-medium hover:bg-white/3 focus-visible:-outline-offset-2 active:bg-white/5"
      >
        <span className="flex-1">
          All sessions <span className="sr-only">in {name}</span>
        </span>
        <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      </a>
    </div>
  );
}

/** `1 working, 2 need you`, or when something happened in it last. */
function howItStands({ waiting, running, last_activity_at: last }: RepoSummary, now: number): string {
  const parts = [running > 0 && `${running} working`, waiting > 0 && `${waiting} ${waiting === 1 ? "needs" : "need"} you`];
  return parts.filter(Boolean).join(", ") || (last === null ? "Nothing done yet" : ago(last, now));
}

function Project({ repo, home, news, open, toggle }: {
  repo: RepoSummary;
  home: HomeResponse;
  news: string;
  open: boolean;
  toggle: () => void;
}) {
  const now = useData().now();
  const { name, waiting, running, hidden } = repo;
  return (
    <Slide>
      <Panel className="bg-card">
        <div className="relative flex items-center gap-3 px-4 py-3">
          <ProjectMark name={name} />
          <div className="min-w-0 flex-1">
            <h3 className="leading-[1.35] font-semibold tracking-[-0.018em]">
              <button type="button" aria-expanded={open} onClick={toggle} className={cn(WHOLE_ROW, "block w-full text-start")}>
                <span className="line-clamp-2 wrap-anywhere">{name}</span>
              </button>
            </h3>
            <p className={cn("text-sm", waiting + running > 0 ? "text-medium" : "text-muted-foreground")}>
              {hidden && "Hidden, "}
              {howItStands(repo, now)}
            </p>
          </div>
          <FoldArrow open={open} />
        </div>
        {open && (
          <Unfold>
            <div>
              <Opened name={name} home={home} news={news} />
            </div>
          </Unfold>
        )}
      </Panel>
    </Slide>
  );
}

/** What you keep at hand, from every project, with how it stands. */
function Pinned({ home }: { home: HomeResponse }) {
  if (home.pinned.length === 0) return null;
  return (
    <Section title="Pinned" count={home.pinned.length}>
      <EntryRows entries={home.pinned.map((thread) => entryOf(home, thread))} />
    </Section>
  );
}

const QUIET = "quiet-projects";

/**
 * All projects, each opens in place. `answer` is what the bot said, and `home`
 * has what was just sent from here in it too: that must not move or ask anything.
 */
export function Projects({ answer, home }: { answer: HomeResponse; home: HomeResponse }) {
  const [open, toggle] = useOpen();
  const quiet = useFold(QUIET);
  const shows = (names: readonly string[]) => names.some((name) => open.has(name));
  const { main, rest } = useOrder(answer, (order) => shows(order.main) || (quiet[0] && shows(order.rest)));
  const known = new Map(home.repos.map((repo) => [repo.name, repo]));
  const news = new Map(answer.repos.map((repo) => [repo.name, newsOf(answer, repo)]));
  // One that came while nothing may move goes last.
  const placed = new Set([...main, ...rest]);
  const added = home.repos.map((repo) => repo.name).filter((name) => !placed.has(name));
  const reposOf = (names: readonly string[]) => names.flatMap((name) => known.get(name) ?? []);
  const rows = (repos: readonly RepoSummary[]) =>
    repos.map((repo) => (
      <Project
        key={repo.name}
        repo={repo}
        home={home}
        news={news.get(repo.name) ?? ""}
        open={open.has(repo.name)}
        toggle={() => toggle(repo.name)}
      />
    ));
  const behind = reposOf(rest);
  const hidden = behind.filter((repo) => repo.hidden).length;
  const still = behind.length - hidden;
  const line = [still > 0 && `${still} quiet`, hidden > 0 && `${hidden} hidden`].filter(Boolean).join(", ");
  return (
    <>
      <Pinned home={home} />
      <Section
        title="Projects"
        side={
          <a href={addHref()} className="-my-3 -me-2 inline-flex min-h-11 items-center px-2 font-semibold text-medium hover:text-foreground">
            Add a project
          </a>
        }
      >
        {home.repos.length === 0 && <Empty>No projects yet</Empty>}
        {rows(reposOf([...main, ...added]))}
        {behind.length > 0 && (
          <Folded name={QUIET} title={line} fold={quiet}>
            {rows(behind)}
          </Folded>
        )}
      </Section>
    </>
  );
}
