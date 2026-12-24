import { ChevronRight, MessageCircle, Plus } from "lucide-react";
import type { LiveBlock, LivePageResponse, LiveRow, LiveRowResponse } from "../../contract";
import { Blocks } from "../components/live/blocks";
import { Aged, Broken, Card } from "../components/live/card";
import { Moment } from "../components/live/list";
import { ToneIcon } from "../components/live/tone";
import { WHOLE_ROW } from "../components/links";
import { Content, Message, useScroll, useTitle } from "../components/page";
import { Empty, Panel } from "../components/panel";
import { LiveIcon, TopBar } from "../components/top-bar";
import { buttonVariants } from "../components/ui/button";
import { useLivePage, useLiveRow } from "../lib/data";
import { askHref, liveHref, type RowPlace } from "../lib/router";
import { cn } from "../lib/utils";

/** For a project that has no Live page yet. A row in a panel. */
export const SetUpLive = ({ name }: { name: string }) => (
  <div className="relative flex min-h-12 items-center gap-[0.8125rem] px-4 py-3">
    <LiveIcon aria-hidden className="size-[1.3125rem] shrink-0 text-muted-foreground" />
    <div className="min-w-0 flex-1">
      <a href={askHref(name)} className={cn(WHOLE_ROW, "text-medium")}>
        Set up Live
      </a>
      <p className="text-sm text-muted-foreground">Let this project show what it puts out</p>
    </div>
    <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
  </div>
);

function LivePage({ page: { cards, problems }, name }: { page: LivePageResponse; name: string }) {
  if (cards.length === 0 && problems.length === 0) {
    return (
      <div className="space-y-2 px-3 pt-[1.375rem]">
        <Empty>This project does not show anything yet</Empty>
        <Panel className="border">
          <SetUpLive name={name} />
        </Panel>
      </div>
    );
  }
  return (
    <>
      {cards.map((card) => (
        <Card key={card.name} card={card} project={name} />
      ))}
      <div className="space-y-2 px-3 pt-[1.375rem]">
        {problems.length > 0 && <Broken title="Not everything could be shown" problems={problems} />}
        <a href={askHref(name)} className={cn(buttonVariants(), "w-full")}>
          <Plus aria-hidden />
          Ask for something else here
        </a>
      </div>
    </>
  );
}

/** Its sessions are still here, but the bot has no folder to look in. */
const NoProject = () => (
  <div className="px-3 pt-[1.375rem]">
    <Empty>The bot does not know this project any more</Empty>
  </div>
);

/** What a project puts out: the other side of its page. */
export function LiveTab({ name }: { name: string }) {
  const loaded = useLivePage(name);
  useScroll(loaded.state === "ready", { side: "live" });
  return <Content loaded={loaded}>{(page) => (page ? <LivePage page={page} name={name} /> : <NoProject />)}</Content>;
}

/** Whether the detail starts with it, or with more of it ("bought", "Bought for $20"), so it is not there twice. */
function isSaid(words: string, [first]: readonly LiveBlock[]): boolean {
  const starts = (text: string | null | undefined) => text?.toLowerCase().startsWith(words.toLowerCase()) ?? false;
  switch (first?.kind) {
    case "status":
      return starts(first.word) || starts(first.text);
    case "stats":
      return first.stats[0]?.value === words;
    case "text":
      return starts(first.text);
    default:
      return false;
  }
}

/** What its row in the list says, in full. */
export function RowFacts({ row: { value, text, tone }, detail = [] }: { row: LiveRow; detail?: readonly LiveBlock[] }) {
  const [figure, words] = [value, text].map((part) => (part !== null && !isSaid(part, detail) ? part : null));
  if (!figure && !words) return null;
  return (
    <Panel className="flex items-start gap-[0.8125rem] bg-card px-4 py-4">
      {tone && <ToneIcon tone={tone} className="mt-0.5" />}
      <div className="min-w-0 space-y-0.5">
        {figure && <p className="font-semibold tabular-nums wrap-anywhere">{figure}</p>}
        {words && <p className="text-[0.9375rem] text-medium wrap-anywhere">{words}</p>}
      </div>
    </Panel>
  );
}

/** Its tag and its time, next to the name of the project. */
export const RowLine = ({ row: { tag, at } }: { row: LiveRow }) => (
  <span className="flex shrink-0 gap-2">
    {tag && <span className="max-w-[9rem] truncate">{tag}</span>}
    {at !== null && <Moment ts={at} />}
  </span>
);

export const RowGone = ({ name }: { name: string }) => (
  <Message title="This result is not there any more">
    <a href={liveHref(name)} className={buttonVariants({ variant: "primary" })}>
      To the Live page
    </a>
  </Message>
);

function RowPage({ page: { card, row, detail }, name }: { page: LiveRowResponse; name: string }) {
  return (
    <main className="space-y-2 px-3 pt-3 pb-[max(2.5rem,env(safe-area-inset-bottom))]">
      <Aged card={card}>
        <RowFacts row={row} detail={detail} />
        <Blocks blocks={detail} around={{ project: name, card: null, title: row.title, whole: true }} />
      </Aged>
      <a href={askHref(name, { card: card.name, row: row.id })} className={cn(buttonVariants({ variant: "primary" }), "mt-4 w-full")}>
        <MessageCircle aria-hidden />
        Ask about this
      </a>
    </main>
  );
}

/** One row of a list, with what the project has to say about it. */
export function RowScreen({ name, place }: { name: string; place: RowPlace }) {
  const loaded = useLiveRow(name, place);
  const page = loaded.state === "ready" ? loaded.value : null;
  useTitle(page?.row.title ?? name);
  useScroll(loaded.state === "ready");
  if (loaded.state === "ready" && !page) return <RowGone name={name} />;
  return (
    <div className="mx-auto max-w-2xl">
      <TopBar
        repo={name}
        fallback={liveHref(name)}
        title={<span className="line-clamp-3 wrap-anywhere">{page?.row.title ?? "Result"}</span>}
        line={page && <RowLine row={page.row} />}
      />
      <Content loaded={loaded}>{(value) => value && <RowPage page={value} name={name} />}</Content>
    </div>
  );
}
