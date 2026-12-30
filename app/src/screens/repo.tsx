import { Archive, GitBranch, GitMerge, type LucideIcon } from "lucide-react";
import { type ReactNode, useCallback } from "react";
import type { ArchiveEntry, BranchEntry, RepoResponse } from "../../contract";
import { ActiveGroups } from "../components/entries";
import { FamilyFold } from "../components/family";
import { BackLink, isPlainTap, useHasBack } from "../components/links";
import { More, PagedRows } from "../components/more";
import { FoldArrow, Slide, Unfold, useFold } from "../components/motion";
import { NewSessionIn } from "../components/new-session";
import { useOnItsWay, useStuck } from "../components/not-sent";
import { Content, HomeLink, Message, useScroll, useTitle } from "../components/page";
import { Empty, Panel } from "../components/panel";
import { ProjectMark } from "../components/project";
import { Row, RowTitle, startedElsewhere } from "../components/row";
import { statusOf } from "../components/status";
import { type Loaded, useData, usePaged, useRepo } from "../lib/data";
import { shortAgo } from "../lib/format";
import { layOver, type OnItsWay } from "../lib/overlay";
import { liveHref, replaceAddress, repoHref, type Tab } from "../lib/router";
import { emptyInbox, groupSessions } from "../lib/sessions";
import { cn } from "../lib/utils";
import { LiveTab, SetUpLive } from "./live";

/** One of the folds under everything that is active. */
function Drawer({ name, Icon, title, count, children }: {
  name: string;
  Icon: LucideIcon;
  title: string;
  count: number;
  children: ReactNode;
}) {
  const [open, toggle] = useFold(name);
  return (
    <Slide>
      <section>
        <h2>
          <button
            type="button"
            aria-expanded={open}
            onClick={toggle}
            className="flex min-h-12 w-full items-center gap-[0.8125rem] px-4 py-3 text-start text-medium hover:bg-muted"
          >
            <Icon aria-hidden className="size-[1.3125rem] shrink-0 text-muted-foreground" />
            <span className="flex-1">{title}</span>
            <span className="text-[0.8125rem] text-muted-foreground tabular-nums">{count}</span>
            <FoldArrow open={open} />
          </button>
        </h2>
        {open && (
          <Unfold>
            <div>{children}</div>
          </Unfold>
        )}
      </section>
    </Slide>
  );
}

const PLACE = "archive";

function ArchiveRow({ entry: { thread, family }, here }: { entry: ArchiveEntry; here: string }) {
  return (
    <>
      <Row
        status={statusOf(thread.state)}
        to={thread}
        place={PLACE}
        here={here}
        line={thread.last_line}
        time={thread.last_activity_at}
        from={startedElsewhere(thread)}
        className="bg-transparent"
      />
      {family && <FamilyFold family={family} />}
    </>
  );
}

/** `active`: a page of the archive from before can still hold what has moved up since. */
function ArchiveList({ page, active }: { page: RepoResponse; active: ReadonlySet<string> }) {
  const data = useData();
  const { name } = page.repo;
  const load = useCallback(
    async (cursor: string | null) => {
      const older = cursor === null ? null : await data.archive(name, cursor);
      return older && { items: older.entries, cursor: older.cursor };
    },
    [data, name],
  );
  const { entries, cursor } = page.archive;
  const all = usePaged("archive", { items: entries, cursor }, load, (e) => e.thread.id);
  const paged = { ...all, items: all.items.filter((e) => !active.has(e.thread.id)) };
  return (
    <div className="pb-2">
      <p className="px-4 pb-1 text-sm text-muted-foreground">
        Done and closed sessions rest here. Nothing is deleted.
      </p>
      {entries.length === 0 ? (
        <p className="px-4 py-2 text-[0.9375rem] text-medium">The archive is empty</p>
      ) : (
        <PagedRows name="archive" paged={paged} first={6}>
          {(shown) => (
            <ul className="divided">
              {shown.map((entry) => (
                <li key={entry.thread.id}>
                  <ArchiveRow entry={entry} here={name} />
                </li>
              ))}
            </ul>
          )}
        </PagedRows>
      )}
    </div>
  );
}

function BranchRow({ branch, repo }: { branch: BranchEntry; repo: string }) {
  const now = useData().now();
  const merged = branch.state === "merged";
  const Icon = merged ? GitMerge : GitBranch;
  return (
    <li className="relative flex items-center gap-[0.8125rem] px-4 py-3">
      <Icon aria-hidden className="size-[1.375rem] shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <h3 className="leading-[1.35] font-semibold tracking-[-0.018em]">
          <RowTitle to={{ id: branch.thread_id, title: branch.title, repo }} place="branch" />
        </h3>
        <p className="truncate text-sm text-muted-foreground">
          {merged ? "Merged" : "Not merged yet"}, <span className="font-mono text-[0.8125rem]">{branch.name}</span>
        </p>
      </div>
      <span className="shrink-0 text-[0.8125rem] text-muted-foreground tabular-nums">{shortAgo(branch.at, now)}</span>
    </li>
  );
}

/** Everything in a project that is not in its archive. */
function activeIn(page: RepoResponse) {
  const groups = groupSessions(page, page.threads, true);
  const { inbox, working, resting, pinned, snoozed } = groups;
  const shown = [...inbox, ...working, ...resting, ...pinned].map((entry) => entry.key);
  // The family of one that is put off has no row of its own when nothing else goes on in it.
  const quiet = [...snoozed.map((item) => item.thread_id ?? item.key), ...page.families.map((family) => family.parent.id)];
  return { groups, active: new Set([...shown, ...quiet]) };
}

function Repo({ page }: { page: RepoResponse }) {
  const { repo, branches, archive, live_page: live } = page;
  const { groups, active } = activeIn(page);
  const stuck = useStuck(repo.name).length;
  const idle = active.size + groups.notices.length + groups.outcomes.length + stuck === 0;
  const empty = idle ? "Nothing is active here now" : emptyInbox(groups, stuck);
  const blank = idle && archive.count === 0 && branches.length === 0;
  if (blank) {
    return (
      <div className="space-y-2 px-3 pt-[1.375rem]">
        <Empty>Nothing has been done here yet</Empty>
        {!live && (
          <Panel className="border">
            <SetUpLive name={repo.name} />
          </Panel>
        )}
      </div>
    );
  }
  return (
    <>
      {empty && (
        <div className="px-3 pt-[1.375rem]">
          <Empty>{empty}</Empty>
        </div>
      )}
      <ActiveGroups groups={groups} here={repo.name} />
      <div className="px-3 pt-[1.625rem]">
        <Slide>
          <Panel className="divided border">
            <Drawer name="archive" Icon={Archive} title="Archive" count={archive.count}>
              <ArchiveList page={page} active={active} />
            </Drawer>
            <Drawer name="branches" Icon={GitBranch} title="Branches and merges" count={branches.length}>
              {branches.length === 0 ? (
                <p className="px-4 pb-4 text-[0.9375rem] text-medium">No branches yet</p>
              ) : (
                <More name="branches" items={branches} first={5}>
                  {(shown) => (
                    <ul className="divided">
                      {shown.map((branch) => (
                        <BranchRow key={branch.name} branch={branch} repo={repo.name} />
                      ))}
                    </ul>
                  )}
                </More>
              )}
            </Drawer>
            {!live && <SetUpLive name={repo.name} />}
          </Panel>
        </Slide>
      </div>
    </>
  );
}

/** One half of the switch. It takes the place of the other, so Back leaves the project. */
const TabLink = ({ href, current, children }: { href: string; current: boolean; children: ReactNode }) => (
  <a
    href={href}
    aria-current={current ? "page" : undefined}
    onClick={(event) => {
      if (!isPlainTap(event)) return;
      event.preventDefault();
      if (!current) replaceAddress(href);
    }}
    className={cn(
      // As high to tap as the whole switch.
      "relative flex min-h-10 flex-1 items-center justify-center gap-1.5 rounded-[0.6875rem] text-[0.9375rem] font-semibold after:absolute after:-inset-1",
      current ? "bg-[#2a2e36]" : "text-muted-foreground hover:text-foreground",
    )}
  >
    {children}
  </a>
);

const Tabs = ({ name, tab, active }: { name: string; tab: Tab; active: number }) => (
  <nav aria-label="Parts of this project" className="mx-3 mt-4 flex gap-1 rounded-[0.9375rem] bg-card p-1">
    <TabLink href={repoHref(name)} current={tab === "sessions"}>
      Sessions
      {active > 0 && <span className="text-[0.8125rem] font-medium text-muted-foreground tabular-nums">{active}</span>}
    </TabLink>
    <TabLink href={liveHref(name)} current={tab === "live"}>
      Live
    </TabLink>
  </nav>
);

function SessionsTab({ loaded }: { loaded: Loaded<RepoResponse | null> }) {
  useScroll(loaded.state === "ready");
  return <Content loaded={loaded}>{(page) => page && <Repo page={page} />}</Content>;
}

/** A project's page, with what was just sent from here. */
function useRepoNow(name: string): Loaded<RepoResponse | null> {
  const loaded = useRepo(name);
  const sends = useOnItsWay();
  if (loaded.state !== "ready" || !loaded.value) return loaded;
  const { families } = loaded.value;
  const ours = ({ threadId, repo }: OnItsWay) =>
    repo === name || families.some(({ parent, active }) => parent.id === threadId || active.some((m) => m.id === threadId));
  return { ...loaded, value: layOver(loaded.value, sends, ours) };
}

export function RepoScreen({ name, tab }: { name: string; tab: Tab }) {
  const loaded = useRepoNow(name);
  const back = useHasBack();
  useTitle(tab === "live" ? `Live, ${name}` : name);
  if (loaded.state === "ready" && !loaded.value) {
    return (
      <Message title="This project does not exist">
        <HomeLink />
      </Message>
    );
  }
  const page = loaded.state === "ready" ? loaded.value : null;
  const repo = page?.repo;
  return (
    <main className="mx-auto max-w-3xl pb-10">
      <header className={cn("pt-[1.125rem] pe-5", back ? "ps-2" : "ps-5")}>
        <div className="flex items-center gap-3">
          <BackLink />
          <ProjectMark name={name} className={cn("size-10", back && "-ms-2")} />
          <h1 className="min-w-0 flex-1 text-[1.5625rem] leading-[1.1] font-bold tracking-[-0.035em]">
            <span className="line-clamp-3 wrap-anywhere">{name}</span>
          </h1>
          {page?.settings && <NewSessionIn name={name} />}
        </div>
        {repo && (repo.description || repo.hidden) && (
          <p className={cn("pt-3 text-[0.9375rem] text-muted-foreground", back && "ps-3")}>
            {repo.hidden && "Hidden. "}
            {repo.description}
          </p>
        )}
      </header>
      {(tab === "live" || page?.live_page) && <Tabs name={name} tab={tab} active={page ? activeIn(page).active.size : 0} />}
      {tab === "live" ? <LiveTab name={name} /> : <SessionsTab loaded={loaded} />}
    </main>
  );
}
