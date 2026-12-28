import { ChevronRight, MonitorSmartphone } from "lucide-react";
import type { HomeResponse, RepoSummary } from "../../contract";
import { ActiveGroups, NoticeRows, OutcomeRows } from "../components/entries";
import { WHOLE_ROW } from "../components/links";
import { useFold } from "../components/motion";
import { NewSession } from "../components/new-session";
import { NewVersion } from "../components/new-version";
import { useOnItsWay, useStuck } from "../components/not-sent";
import { Content, useScroll, useTitle } from "../components/page";
import { Empty, Panel, Section } from "../components/panel";
import { ProjectMark } from "../components/project";
import { StatusWord, statusOf } from "../components/status";
import { fullestWeek, UsageAccount } from "../components/usage";
import { useData, useHome } from "../lib/data";
import { layOverHome } from "../lib/overlay";
import { byRecent } from "../lib/project";
import { devicesHref, repoHref } from "../lib/router";
import { emptyInbox, groupSessions, noticesText } from "../lib/sessions";
import { useSidebar } from "../lib/wide";

function Counts({ repo }: { repo: RepoSummary }) {
  if (repo.waiting === 0 && repo.running === 0) return null;
  return (
    <span className="flex flex-wrap gap-x-3 text-[0.8125rem] text-muted-foreground tabular-nums">
      {repo.waiting > 0 && (
        <StatusWord status={statusOf("waiting")}>
          {repo.waiting}
          <span className="sr-only"> need you</span>
        </StatusWord>
      )}
      {repo.running > 0 && (
        <StatusWord status={statusOf("running")}>
          {repo.running}
          <span className="sr-only"> running</span>
        </StatusWord>
      )}
    </span>
  );
}

const ProjectCard = ({ repo }: { repo: RepoSummary }) => (
  <li className="relative min-w-0 overflow-hidden rounded-[1.125rem] bg-card p-[0.8125rem]">
    <ProjectMark name={repo.name} className="size-[2.125rem]" />
    <h3 className="mt-[0.5625rem] mb-1 text-sm leading-[1.35] font-semibold tracking-[-0.018em]">
      <a href={repoHref(repo.name)} className={WHOLE_ROW}>
        <span className="line-clamp-2 wrap-anywhere">{repo.name}</span>
      </a>
    </h3>
    <Counts repo={repo} />
  </li>
);

const ProjectRow = ({ repo }: { repo: RepoSummary }) => (
  <li className="relative flex items-center gap-3 px-4 py-3">
    <ProjectMark name={repo.name} />
    <div className="min-w-0 flex-1">
      <h3 className="leading-[1.35] font-semibold tracking-[-0.018em]">
        <a href={repoHref(repo.name)} className={WHOLE_ROW}>
          <span className="line-clamp-2 wrap-anywhere">{repo.name}</span>
        </a>
      </h3>
      <p className="truncate text-sm text-muted-foreground">
        {repo.hidden && "Hidden. "}
        {repo.description || (repo.hidden ? "" : "No description")}
      </p>
    </div>
    <Counts repo={repo} />
  </li>
);

const CARDS = 3;

function Projects({ repos }: { repos: readonly RepoSummary[] }) {
  const [all, toggle] = useFold("projects");
  const sorted = byRecent(repos);
  return (
    <Section
      title="Projects"
      side={
        sorted.length > CARDS && (
          <button
            type="button"
            aria-expanded={all}
            onClick={toggle}
            className="-my-3 -me-2 min-h-11 px-2 text-muted-foreground hover:text-foreground"
          >
            {all ? "See fewer" : "See all"}
          </button>
        )
      }
    >
      {sorted.length === 0 && <Empty>No projects yet</Empty>}
      {all ? (
        <Panel className="bg-card">
          <ul className="divided">
            {sorted.map((repo) => (
              <ProjectRow key={repo.name} repo={repo} />
            ))}
          </ul>
        </Panel>
      ) : (
        <ul className="grid grid-cols-3 gap-[0.5625rem]">
          {sorted.slice(0, CARDS).map((repo) => (
            <ProjectCard key={repo.name} repo={repo} />
          ))}
        </ul>
      )}
    </Section>
  );
}

const Usage = ({ usage }: { usage: HomeResponse["usage"] }) => {
  const now = useData().now();
  if (usage.length === 0) return null;
  return (
    <Section title="Usage" side={null}>
      <Panel className="divided bg-card">
        {usage.map((account) => (
          <UsageAccount key={account.label} usage={account} now={now} />
        ))}
      </Panel>
    </Section>
  );
};

const More = () => (
  <nav aria-label="More" className="px-3 pt-[1.375rem]">
    <Panel className="bg-card">
      <a
        href={devicesHref()}
        className="flex min-h-14 items-center gap-3 px-4 text-[0.9375rem] font-medium text-medium hover:bg-white/3 focus-visible:-outline-offset-2 active:bg-white/5"
      >
        <MonitorSmartphone aria-hidden className="size-5 shrink-0 text-muted-foreground" />
        <span className="flex-1">Devices and apps</span>
        <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      </a>
    </Panel>
  </nav>
);

/** On a phone: the sessions. They are next to the page on a computer, and then this is what is not one of them. */
function Active({ home }: { home: HomeResponse }) {
  const groups = groupSessions(home);
  const empty = emptyInbox(groups, useStuck().length);
  const { notices, outcomes } = groups;
  if (useSidebar()) {
    return (
      <>
        {notices.length > 0 && (
          <Section title={noticesText(notices)} side={null}>
            <NoticeRows items={notices} />
          </Section>
        )}
        {outcomes.length > 0 && (
          <Section title="Just now" side={null}>
            <OutcomeRows items={outcomes} />
          </Section>
        )}
      </>
    );
  }
  return (
    <>
      {empty && (
        <div className="px-3 pt-[1.375rem]">
          <Empty>{empty}</Empty>
        </div>
      )}
      <ActiveGroups groups={groups} />
    </>
  );
}

function Home({ home: answer }: { home: HomeResponse }) {
  const home = layOverHome(answer, useOnItsWay());
  return (
    <>
      <Active home={home} />
      <Projects repos={home.repos} />
      <Usage usage={home.usage} />
      <More />
    </>
  );
}

export function HomeScreen() {
  const loaded = useHome();
  const sidebar = useSidebar();
  useTitle("Home");
  useScroll(loaded.state === "ready");
  const week = loaded.state === "ready" ? fullestWeek(loaded.value.usage) : null;
  return (
    <main className="mx-auto max-w-3xl pb-10">
      <header className="flex items-center justify-between gap-4 px-5 pt-5">
        <div className="min-w-0">
          <h1 className="text-[1.75rem] leading-[1.1] font-bold tracking-[-0.035em]">Home</h1>
          {week !== null && <p className="pt-0.5 text-[0.8125rem] text-muted-foreground">Week {Math.round(week)}% used</p>}
        </div>
        {loaded.state === "ready" && <NewSession repos={loaded.value.repos} />}
      </header>
      {!sidebar && <NewVersion />}
      {/* The list next to it says so too when this is an old answer. */}
      <Content loaded={loaded} footer={sidebar}>
        {(home) => <Home home={home} />}
      </Content>
    </main>
  );
}
