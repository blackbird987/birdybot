import { Archive, GitBranch, GitMerge, type LucideIcon } from "lucide-react";
import { type ReactNode, useCallback } from "react";
import type { ArchiveEntry, BranchEntry, RepoResponse } from "../../contract";
import { ActiveGroups } from "../components/entries";
import { FamilyFold } from "../components/family";
import { BackLink } from "../components/links";
import { More, PagedRows } from "../components/more";
import { FoldArrow, Slide, Unfold, useFold } from "../components/motion";
import { Content, HomeLink, Message, useScroll, useTitle } from "../components/page";
import { Empty, Panel } from "../components/panel";
import { ProjectMark } from "../components/project";
import { Row, RowTitle } from "../components/row";
import { statusOf } from "../components/status";
import { useData, usePaged, useRepo } from "../lib/data";
import { shortAgo } from "../lib/format";
import { groupSessions } from "../lib/sessions";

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
        from={thread.parent}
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

function Repo({ page }: { page: RepoResponse }) {
  const { repo, branches, archive } = page;
  const groups = groupSessions(page, page.threads);
  const { needsYou, running, yourTurn, pinned } = groups;
  const active = new Set([...needsYou, ...running, ...yourTurn, ...pinned].map((entry) => entry.key));
  const blank = active.size === 0 && archive.count === 0 && branches.length === 0;
  if (blank) {
    return (
      <div className="px-3 pt-[1.375rem]">
        <Empty>Nothing has been done here yet</Empty>
      </div>
    );
  }
  return (
    <>
      {active.size === 0 && (
        <div className="px-3 pt-[1.375rem]">
          <Empty>Nothing is active here now</Empty>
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
          </Panel>
        </Slide>
      </div>
    </>
  );
}

export function RepoScreen({ name }: { name: string }) {
  const loaded = useRepo(name);
  useTitle(name);
  useScroll(loaded.state === "ready");
  if (loaded.state === "ready" && !loaded.value) {
    return (
      <Message title="This project does not exist">
        <HomeLink />
      </Message>
    );
  }
  const repo = loaded.state === "ready" ? loaded.value?.repo : null;
  return (
    <main className="mx-auto max-w-3xl pb-10">
      <header className="px-5 pt-[1.125rem] ps-2">
        <div className="flex items-center gap-3">
          <BackLink />
          <ProjectMark name={name} className="-ms-2 size-10" />
          <h1 className="min-w-0 flex-1 text-[1.5625rem] leading-[1.1] font-bold tracking-[-0.035em]">
            <span className="line-clamp-3 wrap-anywhere">{name}</span>
          </h1>
        </div>
        {repo && (repo.description || repo.hidden) && (
          <p className="ps-3 pt-3 text-[0.9375rem] text-muted-foreground">
            {repo.hidden && "Hidden. "}
            {repo.description}
          </p>
        )}
      </header>
      <Content loaded={loaded}>{(value) => value && <Repo page={value} />}</Content>
    </main>
  );
}
