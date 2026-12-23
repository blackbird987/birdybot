import type { ReactNode } from "react";
import { projectColor } from "../lib/project";
import { cn } from "../lib/utils";

/** The first letter in the project's colour. The name is always next to it. */
export function ProjectMark({ name, className }: { name: string; className?: string }) {
  const letter = name.match(/[\p{L}\p{N}]/u)?.[0] ?? "?";
  return (
    <span
      aria-hidden
      data-project={projectColor(name)}
      className={cn(
        "grid size-9 shrink-0 place-items-center rounded-[0.625rem] bg-project/17 text-[0.9375rem] font-bold text-project uppercase",
        className,
      )}
    >
      {letter}
    </span>
  );
}

/** In the project's colour. `children` for what is called something else there. */
export const ProjectName = ({ name, className, children = name }: { name: string; className?: string; children?: ReactNode }) => (
  <span data-project={projectColor(name)} className={cn("font-semibold text-project", className)}>
    {children}
  </span>
);
