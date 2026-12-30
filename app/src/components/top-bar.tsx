import { ChartNoAxesColumn } from "lucide-react";
import type { ReactNode } from "react";
import { liveHref } from "../lib/router";
import { cn } from "../lib/utils";
import { BackLink, useHasBack } from "./links";
import { ProjectMark, ProjectName } from "./project";
import { buttonVariants } from "./ui/button";

/** What stands for a Live page, wherever something leads to one. */
export const LiveIcon = ChartNoAxesColumn;

/** From a session to what its project puts out. */
export const LiveLink = ({ repo }: { repo: string }) => (
  <a
    href={liveHref(repo)}
    aria-label={`Live page of ${repo}`}
    className={cn(buttonVariants(), "shrink-0 gap-1.5 px-3 text-sm")}
  >
    <LiveIcon aria-hidden />
    Live
  </a>
);

/** Over a page that is about one thing: what it is called, and the project it is from. */
export function TopBar({ repo, title, line, side, fallback, children }: {
  repo: string;
  title: ReactNode;
  /** Next to the name of the project. */
  line?: ReactNode;
  side?: ReactNode;
  /** Where Back leads when you came from nowhere. */
  fallback?: string;
  children?: ReactNode;
}) {
  const back = useHasBack(fallback);
  return (
    <header className="relative z-10 bg-background tall:sticky tall:top-0">
      <div className={cn("flex items-center gap-2 py-2.5 pe-4", back ? "ps-1" : "ps-4")}>
        <BackLink fallback={fallback} />
        <ProjectMark name={repo} className="me-1" />
        <div className="min-w-0 flex-1">
          <h1 className="text-[1.03125rem] leading-[1.3] font-semibold tracking-[-0.02em]">{title}</h1>
          <p className="flex min-w-0 gap-2 text-sm text-muted-foreground">
            <ProjectName name={repo} className="truncate" />
            {line}
          </p>
        </div>
        {side}
      </div>
      {children}
    </header>
  );
}
