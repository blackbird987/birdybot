import { ChevronRight } from "lucide-react";
import type { LiveList, LiveRow } from "../../../contract";
import { useData } from "../../lib/data";
import { when } from "../../lib/format";
import { rowHref } from "../../lib/router";
import { cn } from "../../lib/utils";
import { WHOLE_ROW } from "../links";
import { More } from "../more";
import type { Around } from "./blocks";
import { ToneIcon } from "./tone";

export function Moment({ ts, className }: { ts: number; className?: string }) {
  return (
    <time dateTime={new Date(ts * 1000).toISOString()} className={cn("tabular-nums", className)}>
      {when(ts, useData().now())}
    </time>
  );
}

/** One row. With a detail the whole row leads to it, and that has the full text. */
function Row({ row, around }: { row: LiveRow; around: Around }) {
  const { id, title, tag, text, value, at, tone } = row;
  const leads = row.has_detail && around.card !== null;
  const check = tone !== null && text === null;
  const right = "shrink-0 text-end";
  return (
    <li className={cn("relative flex items-center gap-[0.8125rem] bg-card px-4 py-3", tone === "problem" && "bg-[#1d1f24]")}>
      {tone && <ToneIcon tone={tone} />}
      <div className="min-w-0 flex-1">
        <p
          className={cn(
            "leading-[1.35] tracking-[-0.018em] wrap-anywhere",
            !check || tone === "problem" ? "font-semibold" : "text-[0.9375rem]",
            leads && "line-clamp-2",
          )}
        >
          {leads ? (
            <a href={rowHref(around.project, { card: around.card!, row: id })} className={WHOLE_ROW}>
              {title}
            </a>
          ) : (
            title
          )}
          {tag && <span className="ps-2 text-[0.8125rem] font-normal tracking-normal text-muted-foreground">{tag}</span>}
        </p>
        {text && <p className={cn("text-sm text-muted-foreground wrap-anywhere", leads && "truncate")}>{text}</p>}
      </div>
      {(value !== null || at !== null) && (
        // Next to each other, or the value above the time when that does not fit.
        <div className={cn(right, "max-w-[45%] text-sm", !text && "flex flex-wrap-reverse items-baseline justify-end gap-x-3")}>
          {value !== null && (
            <p className={cn("tabular-nums wrap-anywhere", check && tone !== "problem" ? "text-muted-foreground" : "font-medium text-medium", !text && "order-last")}>
              {value}
            </p>
          )}
          {at !== null && <Moment ts={at} className="block shrink-0 text-[0.8125rem] text-muted-foreground" />}
        </div>
      )}
      {leads && <ChevronRight aria-hidden className="-ms-1.5 -me-1 size-4 shrink-0 text-muted-foreground" />}
    </li>
  );
}

export function List({ block: { title, rows, total, empty }, around }: { block: LiveList; around: Around }) {
  if (rows.length === 0) {
    return <p className="bg-card px-4 py-4 text-[0.9375rem] text-medium wrap-anywhere">{empty ?? "Nothing here now"}</p>;
  }
  const first = around.whole ? 12 : 5;
  return (
    <div className="bg-card">
      {/* A button for one or two more is no shorter than those are. */}
      <More name={around.place} items={rows} first={rows.length <= first + 2 ? rows.length : first}>
        {(shown) => (
          <ul aria-label={title ?? around.title} className="divided">
            {shown.map((row) => (
              <Row key={row.id} row={row} around={around} />
            ))}
          </ul>
        )}
      </More>
      {total !== null && total > rows.length && (
        <p className="border-t border-white/6 px-4 py-3 text-sm text-muted-foreground">
          {total.toLocaleString("en-US")} in all, {rows.length.toLocaleString("en-US")} of them here
        </p>
      )}
    </div>
  );
}
