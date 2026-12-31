import type { WaitingItem } from "../../contract";
import { useData } from "../lib/data";
import { shortAgo } from "../lib/format";
import { accountsHref, devicesHref, repoHref, threadHref } from "../lib/router";
import { timesText } from "../lib/waiting";
import { cn } from "../lib/utils";
import { CARD, NEED, Options } from "./acting";
import { itemGoing, useItemActing } from "./actions";
import { ItemFacts } from "./item-facts";
import { Slide } from "./motion";
import { Panel, Section } from "./panel";
import { ProjectName } from "./project";
import { StatusIcon, waitingStatus } from "./status";

/** Where it belongs, for one that says so. Never to Discord. */
function leadsTo({ opens }: WaitingItem): string | null {
  switch (opens?.to) {
    case "thread":
      return threadHref(opens.id);
    case "repo":
      return repoHref(opens.id);
    case "devices":
      return devicesHref();
    case "accounts":
      return accountsHref();
    // Also a place that this app does not know.
    default:
      return null;
  }
}

/** All of what it says stands there: this is the message itself, and not a row that leads to one. */
function BotMessage({ item, here, need = false }: { item: WaitingItem; here?: string | undefined; need?: boolean }) {
  const { kind, title, detail, repo, since } = item;
  const now = useData().now();
  const { acting, options } = useItemActing(item);
  const to = leadsTo(item);
  const often = timesText(item, now);
  const soft = need ? undefined : "text-medium";
  return (
    <div className="flex gap-[0.8125rem]">
      <StatusIcon status={waitingStatus(kind)} />
      <div className="min-w-0 flex-1 space-y-1 text-[0.9375rem] leading-[1.45]">
        <div className="flex items-baseline justify-between gap-3">
          <h3 className="min-w-0 leading-[1.35] font-semibold tracking-[-0.018em] wrap-anywhere">
            {to === null ? title : <a href={to} className="-my-2 inline-block py-2 underline-offset-4 hover:underline">{title}</a>}
          </h3>
          {since !== null && (
            <time dateTime={new Date(since * 1000).toISOString()} className={cn("shrink-0 text-[0.8125rem] tabular-nums", need ? "opacity-75" : "text-muted-foreground")}>
              {shortAgo(since, now)}
            </time>
          )}
        </div>
        {repo !== null && repo !== here && (
          <p className="text-sm">
            <ProjectName name={repo} />
          </p>
        )}
        {detail && <p className={cn("wrap-anywhere", soft)}>{detail}</p>}
        {often && <p className={cn("text-sm", need ? "opacity-75" : "text-muted-foreground")}>{often}</p>}
        <ItemFacts item={item} />
        <p role="status" className="font-medium empty:hidden">
          {item.busy && itemGoing(item)}
        </p>
        {options.length > 0 && <Options acting={acting} options={options} need={need} narrow className="pt-1.5" />}
      </div>
    </div>
  );
}

/**
 * What the bot has to say itself. What asks for something has a card of its own
 * and is the only thing in amber. The rest shares a panel.
 */
export function FromTheBot({ items, here }: { items: readonly WaitingItem[]; here?: string | undefined }) {
  if (items.length === 0) return null;
  const asks = items.filter(({ kind }) => waitingStatus(kind).tone === "need");
  const tells = items.filter((item) => !asks.includes(item));
  return (
    <Section title="From the bot" count={items.length}>
      {asks.map((item) => (
        <Slide key={item.key}>
          <div className={cn(CARD, NEED)}>
            <BotMessage item={item} here={here} need />
          </div>
        </Slide>
      ))}
      {tells.length > 0 && (
        <Slide>
          <Panel>
            <ul className="divided">
              {tells.map((item) => (
                <li key={item.key} className="bg-card p-4">
                  <BotMessage item={item} here={here} />
                </li>
              ))}
            </ul>
          </Panel>
        </Slide>
      )}
    </Section>
  );
}
