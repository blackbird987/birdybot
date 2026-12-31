import { Search as SearchIcon, X } from "lucide-react";
import { type MouseEvent, type ReactNode, useEffect, useRef, useState } from "react";
import type { FoundSession, FoundText, SearchHit, SearchState, ThreadSummary } from "../../contract";
import { WORDS } from "../components/landing";
import { BackLink, type Heading, useHasBack, useThreadLink, WHOLE_ROW } from "../components/links";
import { GlidingTitle, StillContext } from "../components/motion";
import { useScroll, useTitle } from "../components/page";
import { Panel, Section } from "../components/panel";
import { Problem } from "../components/part";
import { ProjectMark, ProjectName } from "../components/project";
import { ProjectPick } from "../components/project-pick";
import { SEARCH_FIELD, takeKeyboard } from "../components/search-link";
import { Sheet, useSheet } from "../components/sheet";
import { statusOf, StatusIcon } from "../components/status";
import { Button } from "../components/ui/button";
import { useData, useHome } from "../lib/data";
import { date, shortAgo } from "../lib/format";
import { usePages, visit } from "../lib/pages";
import { replaceAddress, repoHref, searchHref, threadHref } from "../lib/router";
import { type Answer, openedLast, placeOf, type Search, type SearchView, useSearch } from "../lib/search";
import { cn } from "../lib/utils";
import { useSidebar } from "../lib/wide";
import { placesOf } from "../lib/words";

/** As much as the bot looks at. */
const MOST = 300;
/** Names of sessions above the messages, until you ask for all of them. */
const NAMES = 3;

/** With a line under it as well, for who sees no colour. */
const Mark = ({ children }: { children: string }) => (
  <mark className="rounded-[0.25rem] bg-[#ffd86640] px-0.5 font-semibold text-foreground underline decoration-[#ffd866] decoration-2 underline-offset-2">
    {children}
  </mark>
);

/** A name, with the words in it marked. */
function Named({ text, words }: { text: string; words: readonly string[] }) {
  const pieces: ReactNode[] = [];
  let at = 0;
  for (const [from, to] of placesOf(text, words)) {
    pieces.push(text.slice(at, from), <Mark key={from}>{text.slice(from, to)}</Mark>);
    at = to;
  }
  return [...pieces, text.slice(at)];
}

const Line = ({ line }: { line: readonly FoundText[] }) => line.map(({ text, marked }, i) => (marked ? <Mark key={i}>{text}</Mark> : text));

const WHO: Record<SearchHit["from"], string | null> = { owner: "You", guest: "Guest", bot: "The bot", session: null };

function Said({ hit }: { hit: SearchHit }) {
  const who = WHO[hit.from];
  return (
    <span className="line-clamp-3 text-[0.9375rem] leading-[1.45] text-medium wrap-anywhere">
      {who && <span className="font-semibold text-foreground">{who}: </span>}
      <Line line={hit.line} />
    </span>
  );
}

/** Opens the session where that was said. The words go along in memory, for the marks. */
function useHitLink(to: Heading, hit: SearchHit, words: string[]) {
  const pages = usePages();
  const href = threadHref(to.id, placeOf(hit.place));
  const onClick = (_event: MouseEvent) => {
    // It opens there again, however it was left the last time.
    pages.delete(href);
    const page = visit(pages, href);
    page.heading = to;
    page.kept.set(WORDS, words);
  };
  return { href, onClick };
}

function Hit({ session, hit, words }: { session: Heading; hit: SearchHit; words: string[] }) {
  const link = useHitLink(session, hit, words);
  return (
    <li className="relative px-4 py-3">
      <a {...link} className={cn(WHOLE_ROW, "flex items-baseline gap-3")}>
        <span className="min-w-0 flex-1">
          <Said hit={hit} />
        </span>
        <time className="shrink-0 text-[0.8125rem] text-muted-foreground">{date(hit.at)}</time>
      </a>
    </li>
  );
}

function FoundIn({ found, answer: { words }, view, search }: { found: FoundSession; answer: Answer; view: SearchView; search: Search }) {
  const session = { id: found.thread, title: found.title, repo: found.repo };
  const [first, ...rest] = found.hits;
  const link = useHitLink(session, first!, words);
  const here = (asked: SearchView["asking"]) => typeof asked === "object" && asked?.thread === found.thread;
  return (
    <Panel className="divided bg-card">
      <div className="relative px-4 py-3">
        <h3 className="leading-[1.35] font-semibold tracking-[-0.018em]">
          <a {...link} className={cn(WHOLE_ROW, "flex items-baseline gap-3")}>
            <span className="line-clamp-2 min-w-0 flex-1 wrap-anywhere">{found.title}</span>
            <time className="shrink-0 text-[0.8125rem] font-normal tracking-normal text-muted-foreground">{date(first!.at)}</time>
          </a>
        </h3>
        <p className="truncate pb-1 text-sm">
          <ProjectName name={found.repo} />
        </p>
        <Said hit={first!} />
      </div>
      {rest.length > 0 && (
        <ul className="divided">
          {rest.map((hit) => (
            <Hit key={hit.place} session={session} hit={hit} words={words} />
          ))}
        </ul>
      )}
      {found.more && (
        <button
          type="button"
          aria-disabled={view.asking !== null}
          onClick={() => search.moreIn(found.thread)}
          className="flex min-h-11 w-full items-center px-4 text-start text-[0.9375rem] font-medium text-medium hover:bg-muted aria-disabled:opacity-60"
        >
          {here(view.asking) ? "Looking" : "More in this session"}
        </button>
      )}
      {here(view.failed) && (
        <div className="px-4 py-3">
          <Problem>{view.problem}</Problem>
        </div>
      )}
    </Panel>
  );
}

function SessionRow({ thread, words }: { thread: ThreadSummary; words: string[] }) {
  const now = useData().now();
  const { on, href, onClick } = useThreadLink({ id: thread.id, title: thread.title, repo: thread.repo ?? "" }, "found");
  return (
    <li className="relative flex items-center gap-[0.8125rem] px-4 py-3">
      <StatusIcon status={statusOf(thread.state)} />
      <div className="min-w-0 flex-1">
        <h3 className="leading-[1.35] font-semibold tracking-[-0.018em]">
          <a href={href} onClick={onClick} className={WHOLE_ROW}>
            <GlidingTitle id={thread.id} on={on}>
              <span className="line-clamp-2 w-fit max-w-full wrap-anywhere">
                <Named text={thread.title} words={words} />
              </span>
            </GlidingTitle>
          </a>
        </h3>
        <p className="flex min-w-0 gap-2 text-sm leading-[1.4] text-muted-foreground">
          {thread.repo !== null && <ProjectName name={thread.repo} className="max-w-[60%] shrink-0 truncate" />}
          <span className="truncate">{thread.last_line}</span>
        </p>
      </div>
      <time className="shrink-0 self-start text-[0.8125rem] text-muted-foreground tabular-nums">{shortAgo(thread.last_activity_at, now)}</time>
    </li>
  );
}

function Sessions({ answer: { sessions, more_sessions, words } }: { answer: Answer }) {
  const [all, setAll] = useState(false);
  const shown = all ? sessions : sessions.slice(0, NAMES);
  return (
    <Section title="Sessions" side={<span />}>
      <Panel className="bg-card">
        <ul className="divided">
          {shown.map((thread) => (
            <SessionRow key={thread.id} thread={thread} words={words} />
          ))}
        </ul>
      </Panel>
      {shown.length < sessions.length && (
        <Button variant="ghost" className="w-full" onClick={() => setAll(true)}>
          All {sessions.length}{more_sessions && " and more"}
        </Button>
      )}
      {shown.length === sessions.length && more_sessions && (
        <p className="px-2 text-sm text-muted-foreground">There are more. Add a word to find the one you mean.</p>
      )}
    </Section>
  );
}

const ProjectRows = ({ names, words }: { names: readonly string[]; words: string[] }) => (
  <Section title="Projects" side={<span />}>
    <Panel className="bg-card">
      <ul className="divided">
        {names.map((name) => (
          <li key={name} className="relative flex min-h-14 items-center gap-3 px-4 py-2.5">
            <ProjectMark name={name} />
            <a href={repoHref(name)} className={cn(WHOLE_ROW, "min-w-0 flex-1 font-semibold wrap-anywhere")}>
              <Named text={name} words={words} />
            </a>
          </li>
        ))}
      </ul>
    </Panel>
  </Section>
);

const Note = ({ children }: { children: ReactNode }) => <p className="px-5 pt-4 text-[0.9375rem] text-medium">{children}</p>;

/** What can make that something is not found although it was said. */
function doubts({ log, older, trouble }: SearchState): string | null {
  if (!log) return "The bot can\u2019t read what it recorded right now, so only names are searched.";
  if (trouble) return "Something is wrong with the search on the PC, so this may not be everything.";
  if (older === "missing") return "Conversations from before the app can\u2019t be searched: the bot has no copy of them.";
  if (older === "partly") return "Some conversations from before the app are not copied yet, so they are not in here.";
  return null;
}

/** For a screen reader, once for every answer. */
function heard({ sessions, projects, found }: Answer): string {
  const many = (n: number, one: string, more: string) => (n === 0 ? [] : [`${n} ${n === 1 ? one : more}`]);
  const parts = [
    ...many(projects.length, "project", "projects"),
    ...many(sessions.length, "session by name", "sessions by name"),
    ...many(found.length, "session with these words in it", "sessions with these words in them"),
  ];
  return parts.length > 0 ? `Found ${parts.join(", ")}` : "Nothing found";
}

function Nothing({ answer, widen }: { answer: Answer; widen: () => void }) {
  const { mine, project, state } = answer;
  const where = [mine && "what you said", project !== null && project].filter(Boolean).join(" in ");
  return (
    <div className="flex flex-col items-start gap-3 px-5 pt-6">
      <p className="font-semibold">{state.stopped ? "Nothing found yet" : `Nothing found${where && ` in ${where}`}`}</p>
      {!state.names_only && !state.stopped && (
        <p className="text-[0.9375rem] text-medium">All words have to be in the same message. Part of a word is enough, so try fewer or shorter ones.</p>
      )}
      {where && <Button onClick={widen}>Search everything</Button>}
    </div>
  );
}

function Results({ answer, view, search, widen }: { answer: Answer; view: SearchView; search: Search; widen: () => void }) {
  const { sessions, projects, found, cursor, state } = answer;
  const none = sessions.length + projects.length + found.length === 0;
  const doubt = doubts(state);
  return (
    <>
      {none && <Nothing answer={answer} widen={widen} />}
      {state.names_only && <Note>Only names were searched. With a word of three letters or more it looks in the conversations too.</Note>}
      {projects.length > 0 && <ProjectRows names={projects} words={answer.words} />}
      {sessions.length > 0 && <Sessions key={answer.id} answer={answer} />}
      {found.length > 0 && (
        <Section title="In conversations" side={<span />}>
          {found.map((session) => (
            <FoundIn key={session.thread} found={session} answer={answer} view={view} search={search} />
          ))}
        </Section>
      )}
      {cursor !== null && (
        <div className="px-3 pt-3">
          {state.stopped && <p className="px-2 pb-2 text-[0.9375rem] text-medium">This takes long, so the bot stopped for a moment. There can be more.</p>}
          <Button className="w-full" aria-disabled={view.asking !== null} onClick={() => search.more()}>
            {view.asking === "more" ? "Looking" : state.stopped ? "Go on searching" : "Show more"}
          </Button>
          {view.failed === "more" && (
            <div className="px-2 pt-3">
              <Problem>{view.problem}</Problem>
            </div>
          )}
        </div>
      )}
      {doubt && <Note>{doubt}</Note>}
    </>
  );
}

/** Before anything is typed. */
function Before() {
  const pages = usePages();
  const [last] = useState(() => openedLast(pages));
  return (
    <>
      <Note>Finds names of sessions and everything that was said in them. Part of a word is enough, and accents and capitals don&rsquo;t matter.</Note>
      {last.length > 0 && (
        <Section title="Opened last" side={<span />} className="text-muted-foreground">
          <ul>
            {last.map((session) => (
              <LastRow key={session.id} session={session} />
            ))}
          </ul>
        </Section>
      )}
    </>
  );
}

function LastRow({ session }: { session: Heading }) {
  const { on, href, onClick } = useThreadLink(session, "opened");
  return (
    <li className="relative flex min-h-12 items-center gap-2 rounded-[0.8125rem] px-2 py-1.5">
      <a href={href} onClick={onClick} className={cn(WHOLE_ROW, "min-w-0 flex-1 text-[0.9375rem] text-medium")}>
        <GlidingTitle id={session.id} on={on}>
          <span className="line-clamp-1 w-fit max-w-full wrap-anywhere">{session.title}</span>
        </GlidingTitle>
      </a>
      {session.repo && <ProjectName name={session.repo} className="max-w-[40%] shrink-0 truncate text-sm" />}
    </li>
  );
}

const Chip = ({ on, onClick, children, ...rest }: { on: boolean; onClick: () => void; children: ReactNode; "aria-haspopup"?: "dialog" }) => (
  <button
    type="button"
    aria-pressed={on}
    onClick={onClick}
    className={cn(
      // 44 px to tap, and it looks lower.
      "relative inline-flex min-h-9 max-w-full min-w-0 items-center gap-1.5 rounded-full px-3.5 text-[0.9375rem] font-medium after:absolute after:-inset-x-0.5 after:-inset-y-1",
      on ? "bg-foreground text-background" : "bg-white/8 text-medium hover:bg-white/12",
    )}
    {...rest}
  >
    {children}
  </button>
);

function Choices({ view: { mine, project }, search, toProject }: { view: SearchView; search: Search; toProject: (name: string | null) => void }) {
  const home = useHome();
  const sheet = useSheet();
  const repos = home.state === "ready" ? home.value.repos : [];
  return (
    <div role="group" aria-label="Where to look" className="flex flex-wrap gap-2 px-5 pt-1 pb-3">
      <Chip
        on={!mine && project === null}
        onClick={() => {
          search.choose({ mine: false, project: null });
          toProject(null);
        }}
      >
        Everything
      </Chip>
      <Chip on={mine} onClick={() => search.choose({ mine: !mine })}>
        My words
      </Chip>
      {project === null ? (
        <Chip on={false} aria-haspopup="dialog" onClick={sheet.open}>
          One project
        </Chip>
      ) : (
        <Chip on onClick={() => toProject(null)}>
          <span className="truncate">{project}</span>
          <X aria-hidden className="size-4 shrink-0" />
          <span className="sr-only">, tap for all projects</span>
        </Chip>
      )}
      <Sheet dialog={sheet.dialog} title="One project" line="Where do you want to look?" close={sheet.close}>
        {sheet.opened > 0 && (
          <ProjectPick
            key={sheet.opened}
            repos={repos}
            pick={(name) => {
              sheet.close();
              toProject(name);
            }}
          />
        )}
      </Sheet>
    </div>
  );
}

function Field({ view, search }: { view: SearchView; search: Search }) {
  const field = useRef<HTMLInputElement>(null);
  const sidebar = useSidebar();
  useEffect(() => {
    if (!search.isNew || !field.current) return;
    search.isNew = false;
    const typed = takeKeyboard(field.current);
    if (typed) search.type(typed);
  }, [search]);
  return (
    <form
      role="search"
      className="relative min-w-0 flex-1"
      onSubmit={(event) => {
        event.preventDefault();
        search.go(view.problem !== null);
        // The list is under the keyboard of a phone.
        if (!sidebar) field.current?.blur();
      }}
    >
      <SearchIcon aria-hidden className="pointer-events-none absolute inset-y-0 start-3.5 my-auto size-5 text-muted-foreground" />
      <input
        ref={field}
        id={SEARCH_FIELD}
        type="search"
        value={view.typed}
        maxLength={MOST}
        onChange={(event) => search.type(event.target.value)}
        aria-label="Search"
        placeholder="Search"
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        enterKeyHint="search"
        className="min-h-11 w-full rounded-[0.8125rem] bg-muted ps-11 pe-12 text-base outline-foreground/45 placeholder:text-muted-foreground focus-visible:outline-1 [&::-webkit-search-cancel-button]:hidden"
      />
      {view.typed !== "" && (
        <Button
          variant="icon"
          aria-label="Clear"
          className="absolute inset-y-0 end-0"
          onClick={() => {
            search.type("");
            field.current?.focus();
          }}
        >
          <X aria-hidden className="size-5!" />
        </Button>
      )}
    </form>
  );
}

/** How far it is, as long as the bot reads everything for the first time. */
function Reading({ view, search }: { view: SearchView; search: Search }) {
  if (view.state?.reading != null) {
    return (
      <Note>
        The bot is still reading everything for the first time, {view.state.reading}% is in. The newest comes first, so older conversations may still be missing here.
      </Note>
    );
  }
  if (view.answer?.state.reading == null) return null;
  return (
    <div className="flex flex-wrap items-center gap-3 px-5 pt-4">
      <p className="text-[0.9375rem] text-medium">Everything is in now.</p>
      <Button onClick={() => search.go(true)}>Search again</Button>
    </div>
  );
}

/** Finds a session by its name, or by something that was said in it. */
export function SearchScreen({ project }: { project: string | null }) {
  const { search, view } = useSearch(project);
  const back = useHasBack();
  const { answer, problem } = view;
  useTitle("Search");
  useScroll(true);
  const id = answer?.id;
  const shown = useRef(id);
  useEffect(() => {
    // Another list starts at its top.
    if (shown.current !== id) window.scrollTo(0, 0);
    shown.current = id;
  }, [id]);
  const toProject = (name: string | null) => replaceAddress(searchHref(name));
  const widen = () => {
    search.choose({ mine: false, project: null });
    toProject(null);
  };
  return (
    <main className="mx-auto max-w-3xl pb-10">
      <h1 className="sr-only">Search</h1>
      <header className="sticky top-0 z-10 bg-background">
        <div className={cn("flex items-center gap-1 pt-2.5 pe-4 pb-2", back ? "ps-1" : "ps-4")}>
          <BackLink />
          <Field view={view} search={search} />
        </div>
        <Choices view={view} search={search} toProject={toProject} />
      </header>
      <p role="status" className="sr-only">
        {answer && heard(answer)}
      </p>
      {/* Every letter gives another list, so nothing in it moves to its place. */}
      <StillContext value={true}>
        <div aria-busy={view.asking === "words"}>
          <Reading view={view} search={search} />
          {view.failed === "words" && (
            <div className="flex flex-col items-start gap-3 px-5 pt-5">
              <Problem>{problem}</Problem>
              {view.typed.trim() !== "" && !answer && <Button onClick={() => search.go(true)}>Try again</Button>}
            </div>
          )}
          {answer ? (
            <Results answer={answer} view={view} search={search} widen={widen} />
          ) : view.typed.trim() === "" ? (
            <Before />
          ) : (
            view.asking && <p className="late px-5 py-6 text-muted-foreground">Looking</p>
          )}
        </div>
      </StillContext>
    </main>
  );
}
