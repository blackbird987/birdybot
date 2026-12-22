import { ChevronDown, ChevronRight } from "lucide-react";
import type { HomeResponse, LiveSession, ThreadSummary, WaitingItem } from "../../../contract";
import { PickerLink } from "../../components/links";
import { More } from "../../components/more";
import { StateIcon, stateView } from "../../components/state";
import { UsageAccount } from "../../components/usage";
import { WaitingIcon } from "../../components/waiting-icon";
import { useData } from "../../lib/data";
import { ago, shortAgo } from "../../lib/format";
import { threadHref } from "../../lib/router";
import { cn } from "../../lib/utils";
import { sortWaiting, waitingLabel } from "../../lib/waiting";

const strip = "flex min-h-11 items-center gap-3 px-4 text-sm";

/** One line in the strip on top. */
function WaitingLine({ item }: { item: WaitingItem }) {
  const inside = (
    <>
      <WaitingIcon kind={item.kind} />
      <span className="min-w-0 flex-1 truncate">
        <span className="text-muted-foreground">{waitingLabel(item.kind).label}: </span>
        {item.title}
      </span>
    </>
  );
  return (
    <li>
      {item.thread_id === null ? (
        <div className={strip}>{inside}</div>
      ) : (
        <a href={threadHref("conversation", item.thread_id)} className={cn(strip, "hover:bg-muted")}>
          {inside}
          <ChevronRight aria-hidden className="size-4 text-muted-foreground" />
        </a>
      )}
    </li>
  );
}

function ThreadRow({
  thread,
  live,
  waiting,
}: {
  thread: ThreadSummary;
  live: LiveSession | undefined;
  waiting: WaitingItem | undefined;
}) {
  const now = useData().now();
  const state = live?.state ?? thread.state;
  const status = live
    ? `${stateView(live.state).label}, ${live.activity}`
    : waiting
      ? waitingLabel(waiting.kind).label
      : stateView(thread.state).label;
  return (
    <li>
      <a href={threadHref("conversation", thread.id)} className="flex gap-3 px-4 py-3 hover:bg-card">
        <span className="mt-0.5 flex size-10 shrink-0 items-center justify-center rounded-full bg-muted">
          <StateIcon state={state} className="size-5" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline gap-3">
            <span className="min-w-0 flex-1 truncate font-medium">{thread.title}</span>
            <span className="text-xs text-muted-foreground tabular-nums">
              {shortAgo(thread.last_activity_at, now)}
            </span>
          </span>
          <span className="block truncate text-[0.9375rem] text-foreground/80">{thread.last_line}</span>
          <span className="block truncate text-xs text-muted-foreground">
            {thread.repo}, {status}
          </span>
        </span>
      </a>
    </li>
  );
}

function Fold({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="group border-t">
      <summary className="flex min-h-12 items-center justify-between px-4 font-medium hover:bg-card">
        {title}
        <ChevronDown aria-hidden className="size-4 text-muted-foreground group-open:rotate-180" />
      </summary>
      <div className="space-y-6 px-4 pt-1 pb-5">{children}</div>
    </details>
  );
}

const Repos = ({ repos }: { repos: HomeResponse["repos"] }) => {
  const now = useData().now();
  return (
    <ul className="space-y-3">
      {repos.map((repo) => (
        <li key={repo.name}>
          <p className="flex justify-between gap-3">
            <span className="font-medium">{repo.name}</span>
            <span className="text-sm text-muted-foreground">
              {repo.last_activity_at === null ? "no activity" : ago(repo.last_activity_at, now)}
            </span>
          </p>
          <p className="text-sm text-muted-foreground">{repo.description}</p>
        </li>
      ))}
    </ul>
  );
};

/** An inbox: one stream of threads, with what waits on you in a strip on top. */
export function ConversationHome({ home }: { home: HomeResponse }) {
  const now = useData().now();
  const waiting = sortWaiting(home.waiting);
  const shown = home.repos.filter((r) => !r.hidden);
  const hidden = home.repos.filter((r) => r.hidden);
  return (
    <div className="mx-auto max-w-2xl pb-10">
      <header className="flex items-center justify-between py-1.5 ps-4 pe-1.5">
        <h1 className="text-xl font-semibold">Threads</h1>
        <PickerLink />
      </header>
      <main>
        <section aria-label="Waiting on you" className="mx-3 mb-2 overflow-hidden rounded-xl border bg-card">
          <h2 className="px-4 pt-2.5 pb-1 text-sm font-semibold">
            {waiting.length === 0 ? "Nothing waits on you" : `${waiting.length} waiting on you`}
          </h2>
          <ul className={waiting.length === 0 ? "pb-1.5" : undefined}>
            <More
              items={waiting}
              first={2}
              render={(item) => <WaitingLine key={item.key} item={item} />}
              className="rounded-none"
            />
          </ul>
        </section>
        {home.recent.length === 0 ? (
          <p className="px-4 py-8 text-muted-foreground">
            No threads yet. Start one in Discord and it shows up here.
          </p>
        ) : (
          <ul aria-label="Threads">
            <More
              items={home.recent}
              first={25}
              render={(thread) => (
                <ThreadRow
                  key={thread.id}
                  thread={thread}
                  live={home.running.find((s) => s.thread_id === thread.id)}
                  waiting={waiting.find((w) => w.thread_id === thread.id)}
                />
              )}
              noun="more threads"
            />
          </ul>
        )}
      </main>
      <footer className="mt-4">
        {home.usage.length > 0 && (
          <Fold title="Usage">
            {home.usage.map((usage) => (
              <UsageAccount key={usage.label} usage={usage} now={now} />
            ))}
          </Fold>
        )}
        {shown.length > 0 && (
          <Fold title={`Repos (${shown.length})`}>
            <Repos repos={shown} />
          </Fold>
        )}
        {hidden.length > 0 && (
          <Fold title={`Hidden repos (${hidden.length})`}>
            <Repos repos={hidden} />
          </Fold>
        )}
      </footer>
    </div>
  );
}
