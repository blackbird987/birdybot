import { BackLink, DiscordLink } from "../../components/links";
import { Flags, MessageBody } from "../../components/message";
import { ThreadStart } from "../../components/screen";
import { runText, StateIcon, stateView } from "../../components/state";
import { type ThreadView, useData } from "../../lib/data";
import { costOf, dollars } from "../../lib/facts";
import { GAP_TEXT, isRunOver, type SaidItem, type ViewItem } from "../../lib/fold";
import { duration, when } from "../../lib/format";
import { cn } from "../../lib/utils";

function Time({ ts }: { ts: number }) {
  return <time className="text-xs text-muted-foreground">{when(ts, useData().now())}</time>;
}

/** A person's words, on the right. Prompts and strangers get the full width. */
function Bubble({ item, discordUrl }: { item: SaidItem; discordUrl: string }) {
  const own = item.actor === "owner" && !item.automated;
  return (
    <div className={cn("flex flex-col gap-1", own ? "items-end ps-8" : "items-start pe-8")}>
      {item.actor === "guest" && <span className="text-xs text-muted-foreground">Guest</span>}
      <div
        className={cn(
          "max-w-full rounded-2xl px-4 py-2.5",
          own ? "rounded-ee-md bg-bubble" : "rounded-es-md border bg-card",
          item.untrusted && "border-dashed border-warning/60",
        )}
      >
        <MessageBody item={item} discordUrl={discordUrl} />
      </div>
      <Flags item={item} />
      <Time ts={item.ts} />
    </div>
  );
}

const Between = ({ children }: { children: React.ReactNode }) => (
  <p className="flex items-center gap-3 text-center text-sm text-muted-foreground before:h-px before:flex-1 before:bg-border after:h-px after:flex-1 after:bg-border">
    <span className="max-w-[75%] wrap-anywhere">{children}</span>
  </p>
);

function Item({ item, discordUrl }: { item: ViewItem; discordUrl: string }) {
  switch (item.type) {
    case "said":
      return <Bubble item={item} discordUrl={discordUrl} />;
    case "run":
      return (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <StateIcon state={item.state} />
          {runText(item)}
        </p>
      );
    case "tap":
      return (
        <div className="flex justify-end">
          <p className="rounded-2xl rounded-ee-md border border-primary/40 px-4 py-2 text-sm">
            {item.actor === "guest" ? "A guest tapped" : "You tapped"} <strong>{item.label}</strong>
            {item.stale && ", too late to count"}
          </p>
        </div>
      );
    case "gap":
      return <Between>{GAP_TEXT}</Between>;
    case "deleted":
      return <Between>A message was deleted</Between>;
    case "line":
      return <Between>{item.text}</Between>;
    case "note":
      return (
        <div className="space-y-1.5 border-s-2 ps-3 text-[0.9375rem]">
          <MessageBody item={item} discordUrl={discordUrl} />
          <Flags item={item} />
        </div>
      );
    default:
      return (
        <article className="space-y-2">
          <MessageBody item={item} discordUrl={discordUrl} />
          <Flags item={item} />
          <p className="text-xs text-muted-foreground">
            <Time ts={item.ts} />
            {item.type === "answer" && costOf(item) !== null && `, ${dollars(costOf(item)!)}`}
          </p>
        </article>
      );
  }
}

/** A chat, opened at the newest message. */
export function ConversationThread({ view }: { view: ThreadView }) {
  const now = useData().now();
  const { thread, live } = view;
  // The live line at the bottom already says this.
  const items = view.items.filter((i) => !(live && i.type === "run" && !isRunOver(i.state)));
  return (
    <div className="mx-auto flex min-h-dvh max-w-2xl flex-col">
      <header className="sticky top-0 z-10 flex items-center gap-1 border-b bg-background py-1.5 pe-3">
        <BackLink look="conversation" />
        <div className="min-w-0 flex-1">
          <h1 className="truncate font-semibold">{thread.title}</h1>
          <p className="truncate text-xs text-muted-foreground">
            {thread.repo}, {stateView(live?.state ?? thread.state).label}
          </p>
        </div>
      </header>
      <main className="flex-1 space-y-5 px-4 py-5">
        <ThreadStart view={view} />
        {items.map((item) => (
          <Item key={item.key} item={item} discordUrl={thread.discord_url} />
        ))}
      </main>
      <footer className="sticky bottom-0 z-10 flex items-center gap-3 border-t bg-card px-4 py-2 pb-[max(0.5rem,env(safe-area-inset-bottom))]">
        {live ? (
          <>
            <StateIcon state={live.state} className="size-5" />
            <p className="min-w-0 flex-1 text-sm">
              <span className="block truncate font-medium">{live.headline}</span>
              <span className="block truncate text-muted-foreground">
                {duration(now - live.started_at)}, {live.activity}
              </span>
            </p>
          </>
        ) : (
          <p className="min-w-0 flex-1 text-sm text-muted-foreground">Nothing is running here</p>
        )}
        <DiscordLink href={thread.discord_url} className="bg-muted px-3">
          Reply in Discord
        </DiscordLink>
      </footer>
    </div>
  );
}
