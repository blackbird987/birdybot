import { CornerDownRight } from "lucide-react";
import type { ReactNode } from "react";
import type { ThreadSummary } from "../../contract";
import { useData } from "../lib/data";
import { shortAgo } from "../lib/format";
import { cn } from "../lib/utils";
import { type Heading, ThreadLink, WHOLE_ROW } from "./links";
import { FoldArrow } from "./motion";
import { ProjectName } from "./project";
import { type Status, StatusIcon } from "./status";

/** What a row is about. Without an id it leads nowhere. */
export interface RowTo {
  id: string | null;
  title: string;
  repo: string | null;
}

export const leadsTo = ({ id, title, repo }: RowTo): Heading | null => (id === null ? null : { id, title, repo: repo ?? "" });

/** The session in another project that started it. */
export function startedElsewhere(thread: ThreadSummary | null): Heading | null {
  const parent = thread?.parent;
  return parent && parent.repo !== thread.repo ? { id: parent.thread_id, title: parent.title, repo: parent.repo } : null;
}

export function RowTitle({ to, place }: { to: RowTo; place: string }) {
  const heading = leadsTo(to);
  return heading ? <ThreadLink to={heading} place={place} /> : <span className="line-clamp-2 wrap-anywhere">{to.title}</span>;
}

/** For a row that opens in place instead of leading somewhere. */
export interface RowFold {
  open: boolean;
  toggle(): void;
}

/** Two of them can have the same title, so the button says of which project it is too. */
const FoldTitle = ({ title, repo, fold: { open, toggle } }: { title: string; repo: string | null; fold: RowFold }) => (
  <button type="button" aria-expanded={open} onClick={toggle} className={cn(WHOLE_ROW, "block w-full text-start")}>
    <span className={cn("wrap-anywhere", !open && "line-clamp-2")}>{title}</span>
    {repo !== null && <span className="sr-only">, {repo}</span>}
  </button>
);

/** The project in its colour, then how it stands. */
export function SubLine({ repo, here, children }: { repo: string | null; here?: string | undefined; children?: ReactNode }) {
  const project = repo !== null && repo !== here;
  if (!project && !children) return null;
  return (
    <p className="flex min-w-0 gap-2 text-sm leading-[1.4] text-muted-foreground">
      {project && <ProjectName name={repo} className={cn("truncate", children && "max-w-[60%] shrink-0")} />}
      {children && <span className="truncate">{children}</span>}
    </p>
  );
}

export interface RowProps {
  status: Status;
  to: RowTo;
  /** Tells two rows of the same thread on one page apart. */
  place: string;
  /** The project this page is about, its name is left out. */
  here?: string | undefined;
  line?: string | undefined;
  /** Unix seconds, for how long ago. */
  time?: number | null | undefined;
  /** The session that started it, when that is worth a line. */
  from?: Heading | null | undefined;
  /** At the end of the row, something to tap besides the row itself. */
  side?: ReactNode;
  /** A tap opens what is under it. */
  fold?: RowFold | undefined;
}

export function RowHead({ status, to, place, here, line, time, from, side, fold }: RowProps) {
  const now = useData().now();
  return (
    <div className="flex items-center gap-[0.8125rem]">
      <StatusIcon status={status} />
      <div className="min-w-0 flex-1">
        <h3 className="leading-[1.35] font-semibold tracking-[-0.018em]">
          {fold ? <FoldTitle title={to.title} repo={to.repo === here ? null : to.repo} fold={fold} /> : <RowTitle to={to} place={place} />}
        </h3>
        <SubLine repo={to.repo} here={here}>
          {line}
        </SubLine>
        {from && (
          <p className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[0.8125rem] text-muted-foreground">
            <CornerDownRight aria-hidden className="size-3.5 shrink-0" />
            <span className="truncate">
              from {from.title}
              {from.repo !== to.repo && (
                <>
                  , <ProjectName name={from.repo} />
                </>
              )}
            </span>
          </p>
        )}
      </div>
      {time != null && (
        <time dateTime={new Date(time * 1000).toISOString()} className="shrink-0 text-[0.8125rem] text-muted-foreground tabular-nums">
          {shortAgo(time, now)}
        </time>
      )}
      {side}
      {fold && <FoldArrow open={fold.open} />}
    </div>
  );
}

/** One session in two lines. The whole row leads to it. */
export const Row = ({ className = "bg-card", ...head }: RowProps & { className?: string }) => (
  <div className={cn("relative px-4 py-3", className)}>
    <RowHead {...head} />
  </div>
);
