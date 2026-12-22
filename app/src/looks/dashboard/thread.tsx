import { ChevronDown, Hand } from "lucide-react";
import { BackLink, DiscordLink } from "../../components/links";
import { Flags, MessageBody } from "../../components/message";
import { ThreadStart } from "../../components/screen";
import { runText, StateBadge, StateIcon } from "../../components/state";
import { type ThreadView, useData } from "../../lib/data";
import { costOf, dollars, openPoints, threadFacts } from "../../lib/facts";
import { GAP_TEXT, groupTurns, type Turn, type ViewItem } from "../../lib/fold";
import { duration, headline, when } from "../../lib/format";

function Summary({ view }: { view: ThreadView }) {
  const now = useData().now();
  const { thread, live } = view;
  const facts = threadFacts(view.items);
  const rows: [string, string][] = [
    ["Last answer", facts.headline ?? "None yet"],
    ...(live ? [["Now", `${live.headline}. ${live.activity}`] as [string, string]] : []),
  ];
  const small: [string, string][] = [
    ["Cost", facts.cost === null ? "-" : dollars(facts.cost)],
    live ? ["Running for", duration(now - live.started_at)] : ["Last activity", when(thread.last_activity_at, now)],
    ["Branch", facts.branch ?? "none"],
  ];
  return (
    <section aria-label="Summary" className="space-y-4 rounded-xl border bg-card p-4">
      <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        <StateBadge state={live?.state ?? thread.state} />
        {thread.repo}
      </div>
      <dl className="space-y-3">
        {rows.map(([name, value]) => (
          <div key={name}>
            <dt className="text-sm text-muted-foreground">{name}</dt>
            <dd className="wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
      <dl className="grid grid-cols-3 gap-3 border-t pt-3">
        {small.map(([name, value]) => (
          <div key={name} className="min-w-0">
            <dt className="text-sm text-muted-foreground">{name}</dt>
            <dd className="font-medium wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="space-y-2 border-t pt-3">
        <h2 className="text-sm text-muted-foreground">Open for you</h2>
        {facts.open.length === 0 ? (
          <p>Nothing</p>
        ) : (
          <ul className="space-y-1">
            {facts.open.map((point) => (
              <li key={point} className="flex gap-2">
                <Hand aria-hidden className="mt-1 size-4 shrink-0 text-warning-ink" />
                {point}
              </li>
            ))}
          </ul>
        )}
        <DiscordLink href={thread.discord_url} className="mt-1 w-full">
          Reply in Discord
        </DiscordLink>
      </div>
    </section>
  );
}

function Item({ item, discordUrl }: { item: ViewItem; discordUrl: string }) {
  const now = useData().now();
  if (item.type === "run") {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <StateIcon state={item.state} />
        {runText(item)}
      </p>
    );
  }
  if (item.type === "gap" || item.type === "deleted" || item.type === "line" || item.type === "tap") {
    const text =
      item.type === "gap"
        ? GAP_TEXT
        : item.type === "deleted"
          ? "A message was deleted"
          : item.type === "tap"
            ? `${item.actor === "guest" ? "A guest" : "You"} tapped ${item.label}${item.stale ? ", too late to count" : ""}`
            : item.text;
    return <p className="text-sm text-muted-foreground wrap-anywhere">{text}</p>;
  }
  return (
    <div className="space-y-2">
      <MessageBody item={item} discordUrl={discordUrl} />
      <Flags item={item} />
      <p className="text-xs text-muted-foreground">
        {when(item.ts, now)}
        {item.type === "answer" && item.meta.Duration && `, ${item.meta.Duration}`}
        {item.type === "answer" && costOf(item) !== null && `, ${dollars(costOf(item)!)}`}
      </p>
    </div>
  );
}

/** How a turn stands: its last run, unless something in it waits on you. */
function turnState(turn: Turn): string {
  if (openPoints(turn.items).length > 0) return "waiting";
  if (turn.answer?.status === "failed") return "failed";
  return turn.items.findLast((item) => item.type === "run")?.state ?? "completed";
}

function turnTitle({ opener, items }: Turn): string {
  if (opener?.type === "tap") return `Picked: ${opener.label}`;
  if (opener) return headline(opener.body);
  const first = items[0];
  return first?.type === "line" ? first.text : "Before the first question";
}

function TurnFold({ turn, open, discordUrl }: { turn: Turn; open: boolean; discordUrl: string }) {
  const now = useData().now();
  const { opener, answer } = turn;
  const ts = opener?.ts ?? turn.items[0]?.ts;
  const said = opener?.type === "said" ? opener : null;
  return (
    <li className="relative ps-8 before:absolute before:inset-y-0 before:start-[0.6875rem] before:w-0.5 before:bg-border first:before:top-6 last:before:bottom-auto last:before:h-6">
      <span className="absolute start-0 top-3.5 flex size-6 items-center justify-center rounded-full bg-background">
        <StateIcon state={turnState(turn)} className="size-5" />
      </span>
      <details open={open} className="group">
        <summary className="flex min-h-11 items-start gap-2 rounded-lg px-2 py-3 hover:bg-card">
          <span className="min-w-0 flex-1">
            <span className="line-clamp-2 font-medium wrap-anywhere group-open:line-clamp-1">{turnTitle(turn)}</span>
            <span className="line-clamp-2 text-sm text-muted-foreground group-open:hidden">
              {answer ? headline(answer.body) : turn.items.length > 0 ? "No answer in this turn" : ""}
            </span>
            {ts !== undefined && (
              <span className="text-xs text-muted-foreground">
                {when(ts, now)}
                {answer && costOf(answer) !== null && `, ${dollars(costOf(answer)!)}`}
              </span>
            )}
          </span>
          <ChevronDown aria-hidden className="mt-1 size-4 shrink-0 text-muted-foreground group-open:rotate-180" />
        </summary>
        <div className="space-y-5 px-2 pt-1 pb-6">
          {said && (
            <div className="rounded-lg bg-bubble/60 p-3">
              <Item item={said} discordUrl={discordUrl} />
            </div>
          )}
          {turn.items.map((item) => (
            <Item key={item.key} item={item} discordUrl={discordUrl} />
          ))}
        </div>
      </details>
    </li>
  );
}

/** What stands now in one panel, then every turn as a fold, newest first. */
export function DashboardThread({ view }: { view: ThreadView }) {
  const turns = groupTurns(view.items).reverse();
  return (
    <div className="mx-auto max-w-6xl px-3 pb-10">
      <header className="flex items-start gap-1 py-1.5">
        <BackLink look="dashboard" />
        <h1 className="min-w-0 flex-1 py-2 text-lg leading-7 font-semibold wrap-anywhere">{view.thread.title}</h1>
      </header>
      <main className="grid grid-cols-[minmax(0,1fr)] items-start gap-5 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <div className="lg:sticky lg:top-3">
          <Summary view={view} />
        </div>
        <section>
          <h2 className="mb-1 px-1 font-semibold">Turns, newest first</h2>
          <ol>
            {turns.map((turn, n) => (
              <TurnFold key={turn.key} turn={turn} open={n === 0} discordUrl={view.thread.discord_url} />
            ))}
          </ol>
          <ThreadStart view={view} className="mt-3 px-1" />
        </section>
      </main>
    </div>
  );
}
