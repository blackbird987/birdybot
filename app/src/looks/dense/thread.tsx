import { ArrowDown, ArrowUp } from "lucide-react";
import { useState } from "react";
import { BackLink, DiscordLink } from "../../components/links";
import { Flags, MessageBody } from "../../components/message";
import { ThreadStart } from "../../components/screen";
import { runText, stateView } from "../../components/state";
import { Button } from "../../components/ui/button";
import { type ThreadView, useData } from "../../lib/data";
import { costOf, dollars } from "../../lib/facts";
import { type ContentItem, GAP_TEXT, type ViewItem } from "../../lib/fold";
import { clock, date, duration } from "../../lib/format";
import { cn } from "../../lib/utils";

/** Who a line is by, in words short enough for a column. */
function markOf(item: ViewItem): { mark: string; ink: string } {
  const quiet = "text-muted-foreground";
  switch (item.type) {
    case "said":
      if (item.untrusted) return { mark: "ext", ink: "text-warning-ink" };
      if (item.automated) return { mark: "auto", ink: quiet };
      return { mark: item.actor === "guest" ? "gst" : "you", ink: "text-primary" };
    case "tap":
      return { mark: item.actor === "guest" ? "gst" : "you", ink: "text-primary" };
    case "answer":
      return item.status === "failed"
        ? { mark: "fail", ink: "text-critical-ink" }
        : { mark: "bot", ink: "text-foreground" };
    case "run":
      return { mark: "run", ink: quiet };
    case "card":
      return { mark: "card", ink: "text-foreground" };
    case "files":
      return { mark: "file", ink: quiet };
    case "gap":
      return { mark: "gap", ink: "text-warning-ink" };
    default:
      return { mark: "log", ink: quiet };
  }
}

const isLong = (item: ContentItem) => item.body.length > 700 || item.body.split("\n").length > 12;

/** A long answer shows its start, and all of it on request. */
function Clamped({ item, discordUrl }: { item: ContentItem; discordUrl: string }) {
  const [open, setOpen] = useState(false);
  const clamp = isLong(item) && !open;
  return (
    <>
      <div
        onFocusCapture={clamp ? () => setOpen(true) : undefined}
        className={cn(clamp && "max-h-44 overflow-clip mask-b-from-60%")}
      >
        <MessageBody item={item} discordUrl={discordUrl} />
      </div>
      {isLong(item) && (
        <Button variant="ghost" className="-ms-3 text-[0.8125rem]" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Show less" : `Show all, ${item.body.split(/\s+/).length} words`}
        </Button>
      )}
    </>
  );
}

function lineOf(item: ViewItem): string | null {
  switch (item.type) {
    case "run":
      return runText(item);
    case "tap":
      return `tapped ${item.label}${item.stale ? ", too late to count" : ""}`;
    case "gap":
      return GAP_TEXT;
    case "deleted":
      return "A message was deleted";
    case "line":
      return item.text;
    default:
      return null;
  }
}

function LogRow({ item, discordUrl }: { item: ViewItem; discordUrl: string }) {
  const { mark, ink } = markOf(item);
  const content = "buttons" in item ? item : null;
  return (
    <li
      data-answer={item.type === "answer" || undefined}
      className={cn(
        "grid scroll-mt-16 grid-cols-[2.75rem_2.25rem_minmax(0,1fr)] gap-x-1 px-3 py-1.5",
        item.type === "said" && "border-y bg-bubble/50",
        item.type === "answer" && "border-t",
      )}
    >
      <time className="pt-px font-mono text-xs text-muted-foreground">{clock(item.ts)}</time>
      <span className={cn("pt-px font-mono text-xs font-semibold", ink)}>{mark}</span>
      {content ? (
        <div className="min-w-0 space-y-1.5">
          <Clamped item={content} discordUrl={discordUrl} />
          <Flags item={content} />
          {content.type === "answer" && costOf(content) !== null && (
            <p className="font-mono text-xs text-muted-foreground">
              {[dollars(costOf(content)!), content.meta.Duration, content.meta.Branch].filter(Boolean).join("  ")}
            </p>
          )}
        </div>
      ) : (
        <p className="min-w-0 text-muted-foreground wrap-anywhere">{lineOf(item)}</p>
      )}
    </li>
  );
}

/** Room for the bar on top. */
const TOP = 64;

function jump(direction: 1 | -1) {
  const answers = [...document.querySelectorAll<HTMLElement>("[data-answer]")];
  const tops = answers.map((el) => Math.round(el.getBoundingClientRect().top) - TOP);
  const at = direction === 1 ? tops.findIndex((top) => top > 2) : tops.findLastIndex((top) => top < -2);
  if (at >= 0) answers[at]?.scrollIntoView({ block: "start" });
  else window.scrollTo(0, direction === 1 ? document.documentElement.scrollHeight : 0);
}

/** A log: time, who, text. */
export function DenseThread({ view }: { view: ThreadView }) {
  const now = useData().now();
  const { thread, live, items } = view;
  const days = Map.groupBy(items, (item) => date(item.ts));
  return (
    <div className="mx-auto flex min-h-dvh max-w-5xl flex-col text-[0.8125rem]">
      <header className="sticky top-0 z-10 flex items-center border-b bg-background py-1 pe-2">
        <BackLink look="dense" />
        <h1 className="min-w-0 flex-1 truncate text-sm font-semibold">
          {thread.title}
          <span className="font-normal text-muted-foreground"> {thread.repo}</span>
        </h1>
        <span className="ps-2 font-mono text-xs text-muted-foreground">
          {stateView(live?.state ?? thread.state).label.toLowerCase()}
        </span>
      </header>
      <main className="flex-1 pb-4">
        <ThreadStart view={view} className="px-3 py-2" />
        {[...days].map(([day, rows]) => (
          <section key={day}>
            <h2 className="px-3 pt-3 pb-1 font-mono text-xs text-muted-foreground">{day}</h2>
            <ol>
              {rows.map((item) => (
                <LogRow key={item.key} item={item} discordUrl={thread.discord_url} />
              ))}
            </ol>
          </section>
        ))}
        {live && (
          <p className="grid grid-cols-[2.75rem_2.25rem_minmax(0,1fr)] gap-x-1 border-t px-3 py-1.5">
            <span className="pt-px font-mono text-xs text-muted-foreground">now</span>
            <span className="pt-px font-mono text-xs font-semibold text-good-ink">live</span>
            <span className="min-w-0 wrap-anywhere">
              {live.headline}, {duration(now - live.started_at)}
              <span className="block font-mono text-xs text-muted-foreground">{live.activity}</span>
            </span>
          </p>
        )}
      </main>
      <footer className="sticky bottom-0 z-10 flex items-center gap-1 border-t bg-card px-2 py-1 pb-[max(0.25rem,env(safe-area-inset-bottom))]">
        <Button variant="icon" aria-label="Previous answer" onClick={() => jump(-1)}>
          <ArrowUp aria-hidden />
        </Button>
        <Button variant="ghost" onClick={() => jump(1)}>
          Next answer
          <ArrowDown aria-hidden />
        </Button>
        <DiscordLink href={thread.discord_url} variant="ghost" className="ms-auto">
          Reply in Discord
        </DiscordLink>
      </footer>
    </div>
  );
}
