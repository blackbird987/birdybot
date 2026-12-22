import { type ReactNode, useState } from "react";
import type { HomeResponse, RepoSummary, Usage } from "../../../contract";
import { PickerLink } from "../../components/links";
import { More } from "../../components/more";
import { StateIcon, stateView } from "../../components/state";
import { usageProblem } from "../../components/usage";
import { WaitingIcon } from "../../components/waiting-icon";
import { useData } from "../../lib/data";
import { duration, shortAgo } from "../../lib/format";
import { threadHref } from "../../lib/router";
import { cn } from "../../lib/utils";
import { sortWaiting, waitingLabel } from "../../lib/waiting";

// A finger needs 44 px, a mouse does not.
const row = "flex h-9 pointer-coarse:h-11 items-center gap-2 px-3";

/** One line: mark, tag, text, and what stands on the right. */
function Row({
  icon,
  tag,
  title,
  note,
  end,
  href,
}: {
  icon: ReactNode;
  tag: string;
  title: string;
  note: string | null;
  end: string;
  href: string | null;
}) {
  const inside = (
    <>
      {icon}
      <span className="w-20 shrink-0 truncate font-mono text-xs text-muted-foreground">{tag}</span>
      <span className="min-w-0 flex-1 truncate">
        {title}
        {note && <span className="text-muted-foreground"> {note}</span>}
      </span>
      <span className="shrink-0 font-mono text-xs text-muted-foreground tabular-nums">{end}</span>
    </>
  );
  return (
    <li>
      {href === null ? (
        <div className={row}>{inside}</div>
      ) : (
        <a href={href} className={cn(row, "-outline-offset-2 hover:bg-muted")}>
          {inside}
        </a>
      )}
    </li>
  );
}

function Section({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  return (
    <section>
      <h2 className="sticky top-[3.3125rem] z-10 flex h-7 items-center gap-2 border-y bg-card px-3 text-xs font-semibold">
        {title}
        <span className="font-mono font-normal text-muted-foreground">{count}</span>
      </h2>
      <ul>{children}</ul>
    </section>
  );
}

const pct = (n: number | null) => (n === null ? "?" : `${Math.round(n)}%`);

function UsageRow({ usage, now }: { usage: Usage; now: number }) {
  const problem = usageProblem(usage);
  const note = [
    usage.session_pct !== null && `session ${pct(usage.session_pct)}`,
    ...usage.scoped.map((s) => `${s.name} ${pct(s.pct)}`),
    problem?.toLowerCase(),
  ].filter(Boolean);
  return (
    <Row
      icon={<StateIcon state={problem ? "failed" : "completed"} label={problem ?? "Signed in"} />}
      tag={usage.label}
      title={`week ${pct(usage.week_pct)}`}
      note={note.join(", ")}
      end={usage.stale && usage.fetched_at !== null ? `${shortAgo(usage.fetched_at, now)} old` : ""}
      href={null}
    />
  );
}

type Filter = "all" | "waiting" | "running";
const FILTERS: Filter[] = ["all", "waiting", "running"];

/** One list with one line per thing, and a filter that stays in view. */
export function DenseHome({ home }: { home: HomeResponse }) {
  const now = useData().now();
  const [filter, setFilter] = useState<Filter>("all");
  const [repo, setRepo] = useState("");
  const inRepo = (name: string | null) => repo === "" || name === repo;
  const waiting = sortWaiting(home.waiting).filter((w) => inRepo(w.repo));
  const running = home.running.filter((s) => inRepo(s.repo));
  const busy = new Set([...waiting, ...running].map((x) => x.thread_id));
  // A thread that is listed above would only be here twice.
  const recent = home.recent.filter((t) => inRepo(t.repo) && !busy.has(t.id));
  const hidden = home.repos.filter((r) => r.hidden);

  const show = (what: Filter) => filter === "all" || filter === what;
  const nothing =
    (!show("waiting") || waiting.length === 0) &&
    (!show("running") || running.length === 0) &&
    (filter !== "all" || recent.length === 0);

  const repoIcon = (r: RepoSummary) => {
    if (r.running > 0) return <StateIcon state="running" />;
    if (r.waiting > 0) return <StateIcon state="waiting" />;
    return <StateIcon state="completed" label="Quiet" />;
  };
  const repoRow = (r: RepoSummary) => (
    <Row
      key={r.name}
      icon={repoIcon(r)}
      tag={`${r.running}r ${r.waiting}w`}
      title={r.name}
      note={r.description}
      end={r.last_activity_at === null ? "" : shortAgo(r.last_activity_at, now)}
      href={null}
    />
  );

  return (
    <div className="mx-auto max-w-5xl pb-10 text-[0.8125rem]">
      <header className="sticky top-0 z-20 flex items-center gap-1 border-b bg-background px-1 py-1">
        <h1 className="sr-only">All work</h1>
        <div role="group" aria-label="Filter" className="flex">
          {FILTERS.map((name) => {
            const count = name === "waiting" ? waiting.length : name === "running" ? running.length : null;
            return (
              <button
                key={name}
                type="button"
                aria-pressed={filter === name}
                onClick={() => setFilter(name)}
                className="min-h-11 rounded-md px-2.5 text-muted-foreground capitalize aria-pressed:bg-muted aria-pressed:font-semibold aria-pressed:text-foreground"
              >
                {name}
                {count !== null && <span className="ms-1 font-mono text-xs">{count}</span>}
              </button>
            );
          })}
        </div>
        <select
          aria-label="Repo"
          value={repo}
          onChange={(e) => setRepo(e.target.value)}
          className="h-11 min-w-0 flex-1 rounded-md border bg-card px-2"
        >
          <option value="">All repos</option>
          {home.repos.map((r) => (
            <option key={r.name}>{r.name}</option>
          ))}
        </select>
        <PickerLink />
      </header>
      <main>
        {nothing && (
          <p className="px-3 py-6 text-sm text-muted-foreground">
            {home.recent.length === 0 ? "Nothing here yet. Start a thread in Discord." : "Nothing matches this filter."}
          </p>
        )}
        {show("waiting") && waiting.length > 0 && (
          <Section title="Waiting on you" count={waiting.length}>
            <More
              key={`${filter}/${repo}`}
              items={waiting}
              first={filter === "waiting" ? 25 : 12}
              className="rounded-none text-[0.8125rem]"
              render={(w) => (
                <Row
                  key={w.key}
                  icon={<WaitingIcon kind={w.kind} />}
                  tag={waitingLabel(w.kind).short}
                  title={w.title}
                  note={w.repo}
                  end={w.since === null ? "" : shortAgo(w.since, now)}
                  href={w.thread_id && threadHref("dense", w.thread_id)}
                />
              )}
            />
          </Section>
        )}
        {show("running") && running.length > 0 && (
          <Section title="Running" count={running.length}>
            {running.map((s) => (
              <Row
                key={s.instance_id}
                icon={<StateIcon state={s.state} />}
                tag={s.state === "stalled" ? "quiet" : s.repo}
                title={s.headline}
                note={s.activity}
                end={duration(now - s.started_at)}
                href={threadHref("dense", s.thread_id)}
              />
            ))}
          </Section>
        )}
        {filter === "all" && recent.length > 0 && (
          <Section title="Other threads" count={recent.length}>
            <More
              key={repo}
              items={recent}
              first={15}
              className="rounded-none text-[0.8125rem]"
              render={(t) => (
                <Row
                  key={t.id}
                  icon={<StateIcon state={t.state} />}
                  tag={stateView(t.state).label.toLowerCase()}
                  title={t.title}
                  note={t.last_line}
                  end={shortAgo(t.last_activity_at, now)}
                  href={threadHref("dense", t.id)}
                />
              )}
            />
          </Section>
        )}
        {filter === "all" && repo === "" && home.usage.length > 0 && (
          <Section title="Usage" count={home.usage.length}>
            {home.usage.map((usage) => (
              <UsageRow key={usage.label} usage={usage} now={now} />
            ))}
          </Section>
        )}
        {filter === "all" && repo === "" && home.repos.length > 0 && (
          <Section title="Repos" count={home.repos.length}>
            {home.repos.filter((r) => !r.hidden).map(repoRow)}
            {hidden.length > 0 && (
              <li>
                <details>
                  <summary className="flex min-h-11 items-center px-3 text-muted-foreground hover:bg-muted">
                    Hidden repos ({hidden.length})
                  </summary>
                  <ul>{hidden.map(repoRow)}</ul>
                </details>
              </li>
            )}
          </Section>
        )}
      </main>
    </div>
  );
}
