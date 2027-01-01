import { ChevronRight, Settings as SettingsIcon } from "lucide-react";
import type { HomeResponse } from "../../contract";
import { ActiveGroups, NoticeRows, OutcomeRows } from "../components/entries";
import { FromTheBot } from "../components/from-bot";
import { NewSession } from "../components/new-session";
import { NewVersion } from "../components/new-version";
import { useOnItsWay, useStuck } from "../components/not-sent";
import { AT_THE_BOTTOM, Content, DiscordAway, useScroll, useTitle } from "../components/page";
import { Empty, Panel, Section } from "../components/panel";
import { Projects, useNewOrder } from "../components/projects";
import { SearchLink } from "../components/search-link";
import { TabLink, Tabs } from "../components/tabs";
import { fullestWeek, UsageAccount } from "../components/usage";
import { useData, useHome } from "../lib/data";
import { layOverHome } from "../lib/overlay";
import { INBOX_LIST, useFrozen } from "../lib/picking";
import { homeHref, type HomeView, projectsHref, type Sample, settingsHref } from "../lib/router";
import { emptyInbox, groupSessions, noticesText } from "../lib/sessions";
import { useSidebar } from "../lib/wide";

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
        href={settingsHref()}
        className="flex min-h-14 items-center gap-3 px-4 text-[0.9375rem] font-medium text-medium hover:bg-white/3 focus-visible:-outline-offset-2 active:bg-white/5"
      >
        <SettingsIcon aria-hidden className="size-5 shrink-0 text-muted-foreground" />
        <span className="flex-1">Settings</span>
        <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      </a>
    </Panel>
  </nav>
);

/** What is not a session and still wants to be seen. On a computer: the sessions are next to the page. */
function Apart({ home }: { home: HomeResponse }) {
  const { bot, notices, outcomes } = groupSessions(home);
  return (
    <>
      <FromTheBot items={bot} />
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

function Inbox({ home: answer }: { home: HomeResponse }) {
  useNewOrder();
  const home = useFrozen(INBOX_LIST, answer);
  const groups = groupSessions(home);
  const empty = emptyInbox(groups, useStuck().length);
  return (
    <>
      {empty && (
        <div className="px-3 pt-[1.375rem]">
          <Empty>{empty}</Empty>
        </div>
      )}
      <ActiveGroups groups={groups} />
      <Usage usage={home.usage} />
      <More />
    </>
  );
}

function Home({ home: answer, view }: { home: HomeResponse; view: HomeView }) {
  const home = layOverHome(answer, useOnItsWay());
  if (useSidebar()) {
    return (
      <>
        <Apart home={home} />
        <Projects answer={answer} home={home} />
        <Usage usage={home.usage} />
        <More />
      </>
    );
  }
  return view === "projects" ? <Projects answer={answer} home={home} /> : <Inbox home={home} />;
}

/** How many ask for something, as many as there are rows in the list. */
function Views({ home, sample, view }: { home: HomeResponse | null; sample: Sample; view: HomeView }) {
  const sends = useOnItsWay();
  return (
    <Tabs label="Parts of home">
      <TabLink href={homeHref(sample)} current={view === "inbox"} count={home ? groupSessions(layOverHome(home, sends)).inbox.length : 0}>
        Inbox
      </TabLink>
      <TabLink href={projectsHref(sample)} current={view === "projects"}>
        Projects
      </TabLink>
    </Tabs>
  );
}

export function HomeScreen({ sample, view }: { sample: Sample; view: HomeView }) {
  const loaded = useHome();
  const sidebar = useSidebar();
  const side = !sidebar && view === "projects" ? "projects" : "";
  useTitle(side ? "Projects" : "Home");
  useScroll(loaded.state === "ready", { side });
  const home = loaded.state === "ready" ? loaded.value : null;
  const week = home && fullestWeek(home.usage);
  return (
    <main className="mx-auto max-w-3xl pb-10">
      <header className="flex items-center justify-between gap-4 px-5 pt-5">
        <div className="min-w-0">
          <h1 className="text-[1.75rem] leading-[1.1] font-bold tracking-[-0.035em]">Home</h1>
          {week !== null && (
            <a href={settingsHref()} className="-mx-2 -my-1.5 inline-flex min-h-11 items-center px-2 text-[0.8125rem] text-muted-foreground hover:text-foreground">
              Week {Math.round(week)}% used
            </a>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {!sidebar && <SearchLink project={null} />}
          {home && <NewSession repos={home.repos} />}
        </div>
      </header>
      {!sidebar && <NewVersion />}
      {!sidebar && <Views home={home} sample={sample} view={view} />}
      {/* The list next to it says so too when this is an old answer. */}
      <Content loaded={loaded} footer={sidebar}>
        {(value) => (
          <>
            <Home home={value} view={view} />
            {loaded.state === "ready" && !loaded.outdated && <DiscordAway since={value.discord_away_since} className={AT_THE_BOTTOM} />}
          </>
        )}
      </Content>
    </main>
  );
}
