import { ChevronDown } from "lucide-react";
import type { ReactNode } from "react";
import type { HomeResponse, LiveSession, RepoSummary, WaitingItem } from "../../../contract";
import { PickerLink } from "../../components/links";
import { More } from "../../components/more";
import { StateBadge } from "../../components/state";
import { Progress } from "../../components/ui/progress";
import { fullestWeek, UsageAccount } from "../../components/usage";
import { WaitingIcon } from "../../components/waiting-icon";
import { useData } from "../../lib/data";
import { ago, duration, shortAgo } from "../../lib/format";
import { threadHref } from "../../lib/router";
import { cn } from "../../lib/utils";
import { groupWaiting, waitingLabel } from "../../lib/waiting";

function Panel({ title, children, className }: { title: string; children: ReactNode; className?: string }) {
  return (
    <section className={cn("rounded-xl border bg-card", className)}>
      <h2 className="px-4 pt-3 pb-2 font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Tile({ label, value, children }: { label: string; value: string; children?: ReactNode }) {
  return (
    <div className="rounded-xl border bg-card px-3 py-2.5">
      <dt className="text-sm text-muted-foreground">{label}</dt>
      <dd>
        <span className="text-3xl font-semibold">{value}</span>
        {children}
      </dd>
    </div>
  );
}

function WaitingRow({ item }: { item: WaitingItem }) {
  const now = useData().now();
  const inside = (
    <>
      <span className="flex gap-3">
        <span className="min-w-0 flex-1 font-medium">{item.title}</span>
        {item.since !== null && (
          <span className="text-sm text-muted-foreground tabular-nums">{shortAgo(item.since, now)}</span>
        )}
      </span>
      <span className="block text-sm text-muted-foreground">
        {item.repo && `${item.repo}: `}
        {item.detail}
      </span>
    </>
  );
  const box = "block min-h-11 py-2 ps-11 pe-4";
  return (
    <li>
      {item.thread_id === null ? (
        <div className={box}>{inside}</div>
      ) : (
        <a href={threadHref("dashboard", item.thread_id)} className={cn(box, "hover:bg-muted")}>
          {inside}
        </a>
      )}
    </li>
  );
}

function WaitingGroup({ kind, items }: { kind: string; items: WaitingItem[] }) {
  return (
    <li className="border-t">
      <details className="group">
        <summary className="flex min-h-12 items-center gap-3 px-4 hover:bg-muted">
          <WaitingIcon kind={kind} />
          <span className="min-w-0 flex-1 truncate">
            {waitingLabel(kind).label}
            <span className="text-sm text-muted-foreground group-open:hidden">&ensp;{items[0]?.title}</span>
          </span>
          <span className="font-semibold tabular-nums">{items.length}</span>
          <ChevronDown aria-hidden className="size-4 text-muted-foreground group-open:rotate-180" />
        </summary>
        <ul className="pb-2">
          {items.map((item) => (
            <WaitingRow key={item.key} item={item} />
          ))}
        </ul>
      </details>
    </li>
  );
}

function RunningCard({ session }: { session: LiveSession }) {
  const now = useData().now();
  const { context_pct: context } = session;
  return (
    <li>
      <a
        href={threadHref("dashboard", session.thread_id)}
        className="block space-y-2 rounded-lg border bg-background p-3 hover:border-primary"
      >
        <span className="flex items-start justify-between gap-3">
          <span className="font-medium">{session.title}</span>
          <StateBadge state={session.state} />
        </span>
        <span className="block text-sm">{session.headline}</span>
        <span className="block truncate font-mono text-xs text-muted-foreground">{session.activity}</span>
        <span className="flex items-center gap-3 text-xs text-muted-foreground tabular-nums">
          <span>{session.repo}</span>
          <span>{duration(now - session.started_at)}</span>
          <span className="ms-auto">{context === null ? "context unknown" : `context ${context}%`}</span>
          {context !== null && <Progress value={context} label="Context used" className="w-16" />}
        </span>
      </a>
    </li>
  );
}

function RepoTile({ repo }: { repo: RepoSummary }) {
  const now = useData().now();
  const counts = [
    repo.running > 0 && `${repo.running} running`,
    repo.waiting > 0 && `${repo.waiting} waiting`,
  ].filter(Boolean);
  return (
    <li className="space-y-1 rounded-lg border bg-background p-3 text-sm">
      <p className="font-medium wrap-anywhere">{repo.name}</p>
      <p>{counts.join(", ") || "Quiet"}</p>
      <p className="text-muted-foreground">
        {repo.last_activity_at === null ? "No activity" : ago(repo.last_activity_at, now)}
      </p>
    </li>
  );
}

const repoGrid = "grid grid-cols-2 gap-2 px-3 pb-3 sm:grid-cols-3";

/** Panels: the figures first, then each subject in its own box. */
export function DashboardHome({ home }: { home: HomeResponse }) {
  const now = useData().now();
  const groups = groupWaiting(home.waiting);
  const week = fullestWeek(home.usage);
  const shown = home.repos.filter((r) => !r.hidden);
  const hidden = home.repos.filter((r) => r.hidden);
  return (
    <div className="mx-auto max-w-6xl px-3 pb-10">
      <header className="flex items-center justify-between py-1.5 ps-1">
        <h1 className="text-xl font-semibold">Overview</h1>
        <PickerLink />
      </header>
      <main className="grid grid-cols-[minmax(0,1fr)] items-start gap-3 lg:grid-cols-2">
        <dl className="grid grid-cols-3 gap-2 lg:col-span-2">
          <Tile label="Waiting" value={String(home.waiting.length)} />
          <Tile label="Running" value={String(home.running.length)} />
          <Tile label="Week used" value={week === null ? "-" : `${Math.round(week)}%`}>
            {week !== null && <Progress value={week} label="Week used" className="mt-1.5" />}
          </Tile>
        </dl>

        <Panel title="Waiting on you" className="overflow-hidden">
          {groups.length === 0 ? (
            <p className="px-4 pb-4 text-muted-foreground">Nothing. Everything is moving without you.</p>
          ) : (
            <ul>
              <More
                items={groups}
                first={7}
                render={({ kind, items }) => <WaitingGroup key={kind} kind={kind} items={items} />}
                noun="more kinds"
                className="rounded-none border-t"
              />
            </ul>
          )}
        </Panel>

        <div className="grid min-w-0 gap-3">
          <Panel title="Running">
            {home.running.length === 0 ? (
              <p className="px-4 pb-4 text-muted-foreground">Nothing is running. Start a thread in Discord.</p>
            ) : (
              <ul className="space-y-2 px-3 pb-3">
                {home.running.map((session) => (
                  <RunningCard key={session.instance_id} session={session} />
                ))}
              </ul>
            )}
          </Panel>

          {home.usage.length > 0 && (
            <Panel title="Usage">
              {home.usage.map((usage) => (
                <UsageAccount key={usage.label} usage={usage} now={now} className="border-t p-4" />
              ))}
            </Panel>
          )}
        </div>

        {home.repos.length > 0 && (
          <Panel title="Repos" className="lg:col-span-2">
            <ul className={repoGrid}>
              {shown.map((repo) => (
                <RepoTile key={repo.name} repo={repo} />
              ))}
            </ul>
            {hidden.length > 0 && (
              <details className="group border-t">
                <summary className="flex min-h-12 items-center justify-between px-4 text-muted-foreground hover:bg-muted">
                  Hidden repos ({hidden.length})
                  <ChevronDown aria-hidden className="size-4 group-open:rotate-180" />
                </summary>
                <ul className={repoGrid}>
                  {hidden.map((repo) => (
                    <RepoTile key={repo.name} repo={repo} />
                  ))}
                </ul>
              </details>
            )}
          </Panel>
        )}
      </main>
    </div>
  );
}
