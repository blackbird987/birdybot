import { Bot, ChevronRight, Network } from "lucide-react";
import { type ReactNode, use, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FamilySummary, LiveSession, ThreadSummary } from "../../contract";
import { type Act, ActingContext, BranchCard, StopRun, useActing } from "../components/actions";
import { Composer, OnTheWay } from "../components/composer";
import { FamilySheet } from "../components/family-sheet";
import { GalleryContext } from "../components/gallery";
import { LaterButton } from "../components/later";
import { DiscordLink, type Heading } from "../components/links";
import { Ask, Flags, MessageBody, type Pick, PickContext } from "../components/message";
import { FoldArrow, GlidingTitle, Unfold, useFold, useSteadyFold } from "../components/motion";
import { ToNewest, useNewest } from "../components/newest";
import { Content, HomeLink, Message, useTitle } from "../components/page";
import { ProjectName } from "../components/project";
import { lineText, runText, StatusIcon, statusOf } from "../components/status";
import { LiveLink, TopBar } from "../components/top-bar";
import { Button } from "../components/ui/button";
import { Viewer } from "../components/viewer";
import { type ThreadView, useData, useThread } from "../lib/data";
import { branchButtons, costOf, dollars, openPoints, threadFacts } from "../lib/facts";
import {
  type AnswerItem, type ContentItem, type FilesItem, groupTurns, isContent, isOpenQuestion, isRunOver, type SaidItem, type Turn,
  type ViewItem,
} from "../lib/fold";
import { date, headline, minutes, when } from "../lib/format";
import { LoginContext } from "../lib/login";
import { LIVE } from "../lib/newest";
import { NoteContext, useLeave } from "../lib/note";
import { usePageMemory } from "../lib/pages";
import { projectColor } from "../lib/project";
import { familyHref, type PicturePlace, threadHref } from "../lib/router";
import { familySize } from "../lib/sessions";
import { asksOwner, loneNote, promptKind, splitQuestion, type StepsBlock, turnBlocks, turnState, turnTitle } from "../lib/turns";
import { cn } from "../lib/utils";

/** What every part of a thread needs to know about the thread it is in. */
type Around = { thread: ThreadSummary; live: LiveSession | null };

function Time({ ts, children }: { ts: number; children?: ReactNode }) {
  return (
    <p className="text-[0.8125rem] text-muted-foreground">
      <time dateTime={new Date(ts * 1000).toISOString()}>{when(ts, useData().now())}</time>
      {children}
    </p>
  );
}

/**
 * What no person wrote. It can be pages long, and it is for the session and
 * not for you, so it is one line until you want to read it.
 */
function Prompt({ item }: { item: SaidItem }) {
  const [open, toggle] = useFold(`prompt:${item.key}`);
  return (
    <section
      aria-label="Automated prompt"
      className={cn("overflow-hidden rounded-[1.125rem] border bg-card", item.untrusted && "border-dashed border-muted-foreground")}
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex min-h-11 w-full items-center gap-2.5 px-4 text-start text-sm hover:bg-muted"
      >
        <Bot aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <span className="max-w-[70%] shrink-0 truncate font-medium text-medium">{promptKind(item)}</span>
        <span className="min-w-0 flex-1 truncate text-muted-foreground">{headline(item.body)}</span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <div className="space-y-3 border-t bg-card px-4 py-3">
            <MessageBody item={item} />
            <Flags item={item} />
            <Time ts={item.ts} />
          </div>
        </Unfold>
      )}
    </section>
  );
}

/** What a person said, the owner's on the right. Never folded. */
function Bubble({ item, thread }: { item: SaidItem; thread: ThreadSummary }) {
  const own = item.actor === "owner";
  return (
    <div className={cn("flex flex-col gap-1.5", own ? "items-end ps-8" : "items-start pe-8")}>
      {item.actor === "guest" && <p className="text-[0.8125rem] text-muted-foreground">Guest</p>}
      <div
        data-project={projectColor(thread.repo)}
        className={cn(
          "max-w-full px-[0.9375rem] py-2.5",
          own
            ? "rounded-[1.25rem_1.25rem_0.375rem_1.25rem] bg-bubble text-bubble-text"
            : "rounded-[1.25rem_1.25rem_1.25rem_0.375rem] border bg-card",
          item.untrusted && "border-dashed border-muted-foreground",
        )}
      >
        <MessageBody item={item} />
      </div>
      <Flags item={item} />
      <Time ts={item.ts} />
    </div>
  );
}

/** A quiet line between two rules. */
const Between = ({ children }: { children: ReactNode }) => (
  <p className="flex items-center gap-3 text-center text-sm text-muted-foreground before:h-px before:flex-1 before:bg-border after:h-px after:flex-1 after:bg-border">
    <span className="max-w-[75%] wrap-anywhere">{children}</span>
  </p>
);

function Step({ item }: { item: ViewItem }) {
  const status = statusOf(item.type === "run" ? item.state : "completed");
  return (
    <StepRow icon={<StatusIcon status={status} hidden={item.type !== "run"} className="size-[1.375rem] bg-card p-0.5" />}>
      {isContent(item) ? <MessageBody item={item} /> : <span className="wrap-anywhere">{lineText(item)}</span>}
    </StepRow>
  );
}

const StepRow = ({ icon, spot, children }: { icon: ReactNode; spot?: string; children: ReactNode }) => (
  <li
    data-spot={spot}
    className="relative flex gap-3 py-[0.34375rem] text-[0.9375rem] text-medium before:absolute before:inset-y-0 before:start-2.5 before:w-0.5 before:bg-rail first:before:top-3 last:before:bottom-auto last:before:h-3"
  >
    <span className="relative">{icon}</span>
    <div className="min-w-0 flex-1">{children}</div>
  </li>
);

/**
 * What a run did on the way to its answer, step by step. Open while it goes
 * on or when it failed, for everything else the answer is what counts.
 */
function Steps({ block, live, open: whole }: { block: StepsBlock; live: LiveSession | null; open: boolean }) {
  const now = useData().now();
  const { run, steps, took } = block;
  const going = live && !isRunOver(run.state) ? live : null;
  // One that ends while you read it stays open.
  const [open, toggle] = useSteadyFold(`steps:${block.key}`, whole && (going !== null || run.state === "failed"));
  const status = statusOf(going?.state ?? run.state);
  if (steps.length === 0 && !going) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <StatusIcon status={status} hidden className="size-4" />
        <span className="min-w-0 wrap-anywhere">{runText(run)}</span>
      </p>
    );
  }
  const count = steps.length + (going ? 1 : 0);
  const time = going ? now - going.started_at : took;
  const waits = going?.state === "queued";
  return (
    <section aria-label="Steps" data-spot={going && !open ? LIVE : undefined} className="overflow-hidden rounded-[1.125rem]">
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex min-h-[3.125rem] w-full items-center gap-2.5 bg-card px-4 text-start hover:bg-muted"
      >
        <StatusIcon status={status} hidden className="size-5" />
        <span className="font-semibold">{status.label}</span>
        <span className="min-w-0 flex-1 truncate text-[0.8125rem] text-muted-foreground">
          {!waits && `${count} ${count === 1 ? "step" : "steps"}`}
          {time !== null && `${waits ? "for" : " in"} ${minutes(time)}`}
        </span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <ol className="bg-card px-4 pb-3">
            {steps.map((item) => (
              <Step key={item.key} item={item} />
            ))}
            {going && (
              <StepRow
                spot={LIVE}
                icon={<StatusIcon status={statusOf(going.state)} hidden className="size-[1.375rem] bg-card p-0.5" />}
              >
                <p className="font-semibold text-foreground wrap-anywhere">{going.headline}</p>
                <p className="text-sm text-muted-foreground wrap-anywhere">{going.activity}</p>
              </StepRow>
            )}
          </ol>
        </Unfold>
      )}
      {going && <StopRun />}
    </section>
  );
}

/** `pictures`: what was posted with it. */
function Answer({ item, pictures, thread }: { item: AnswerItem; pictures: readonly FilesItem[]; thread: ThreadSummary }) {
  const asks = asksOwner(item);
  const { before, question } = asks && isOpenQuestion(item) ? splitQuestion(item.body) : { before: item.body, question: null };
  const cost = costOf(item);
  return (
    <article className="space-y-3">
      <MessageBody item={item} text={before} />
      {pictures.map((posted) => (
        <Posted key={posted.key} item={posted} thread={thread} />
      ))}
      <Flags item={item} />
      <Time ts={item.ts}>
        {item.meta.Duration && `, took ${item.meta.Duration}`}
        {cost !== null && `, ${dollars(cost)}`}
      </Time>
      {asks && (
        <Ask item={item} discordUrl={thread.discord_url}>
          <p className="wrap-anywhere">{question ?? (isOpenQuestion(item) ? "Pick one" : "This waits for you")}</p>
        </Ask>
      )}
    </article>
  );
}

function Posted({ item, thread }: { item: ContentItem; thread: ThreadSummary }) {
  if (asksOwner(item)) {
    return (
      <Ask item={item} discordUrl={thread.discord_url}>
        <MessageBody item={item} />
        <Flags item={item} />
      </Ask>
    );
  }
  return (
    <div className={cn("space-y-3", item.type === "card" && "rounded-[1.125rem] bg-card p-4")}>
      <MessageBody item={item} />
      <Flags item={item} />
    </div>
  );
}

function Item({ item, pictures = [], thread }: { item: ViewItem; pictures?: readonly FilesItem[]; thread: ThreadSummary }) {
  switch (item.type) {
    case "said":
      return item.automated ? <Prompt item={item} /> : <Bubble item={item} thread={thread} />;
    case "answer":
      return <Answer item={item} pictures={pictures} thread={thread} />;
    case "note":
    case "card":
    case "files":
      return <Posted item={item} thread={thread} />;
    case "tap":
      return (
        <p className="ms-auto w-fit max-w-[85%] rounded-[1.25rem_1.25rem_0.375rem_1.25rem] border px-[0.9375rem] py-2 text-[0.9375rem] text-medium wrap-anywhere">
          {lineText(item)}
        </p>
      );
    default:
      return <Between>{lineText(item)}</Between>;
  }
}

/** `open`: with the steps that matter now, see `Steps`. A `data-spot` is where `useNewest` can lead. */
function TurnBody({ turn, open, thread, live }: Around & { turn: Turn; open: boolean }) {
  const blocks = turnBlocks(turn.items);
  return (
    <div className="space-y-[1.125rem]">
      {turn.opener && <Item item={turn.opener} thread={thread} />}
      {blocks.map((block) =>
        block.type === "steps" ? (
          <Steps key={block.key} block={block} open={open} live={live} />
        ) : (
          <div key={block.key} data-spot={block.key}>
            <Item item={block.item} pictures={block.pictures} thread={thread} />
          </div>
        ),
      )}
    </div>
  );
}

/** An earlier turn: one line until you want to read it. */
function OlderTurn({ turn, thread }: { turn: Turn; thread: ThreadSummary }) {
  const [open, toggle] = useFold(`turn:${turn.key}`, openPoints(turn.items).length > 0);
  return (
    <section>
      <h2>
        <button
          type="button"
          aria-expanded={open}
          onClick={toggle}
          className="flex min-h-11 w-full items-center gap-3 text-sm text-muted-foreground before:h-px before:min-w-4 before:flex-1 before:bg-border after:h-px after:min-w-4 after:flex-1 after:bg-border hover:text-foreground"
        >
          <span className="flex min-w-0 items-center gap-2">
            <StatusIcon status={statusOf(turnState(turn))} className="size-[1.0625rem]" />
            <span className="truncate">{turnTitle(turn)}</span>
            <FoldArrow open={open} className="size-3.5 text-current" />
          </span>
        </button>
      </h2>
      {open && (
        <Unfold>
          <div className="bg-background pt-3 pb-5">
            <TurnBody turn={turn} open={false} thread={thread} live={null} />
          </div>
        </Unfold>
      )}
    </section>
  );
}

/** A session from before the log, or one of which nothing came in: what is known, and where the rest is. */
function NothingRecorded({ view: { thread, log_started_at: started } }: { view: ThreadView }) {
  return (
    <section className="space-y-3 py-3">
      <h2 className="font-semibold">Nothing was recorded here</h2>
      {thread.last_line && <p className="text-medium wrap-anywhere">{thread.last_line}</p>}
      <p className="text-sm text-muted-foreground">
        {started === null
          ? "What was said is only in Discord."
          : `Recording started on ${date(started)}. This session is older, so what was said is only in Discord.`}
      </p>
      <DiscordLink href={thread.discord_url}>Read it in Discord</DiscordLink>
    </section>
  );
}

/** What is above the first message on the page. */
function ThreadStart({ view }: { view: ThreadView }) {
  const [loading, setLoading] = useState<"no" | "yes" | "failed">("no");
  if (view.has_earlier) {
    const load = () => {
      setLoading("yes");
      view.loadEarlier().then(
        () => setLoading("no"),
        () => setLoading("failed"),
      );
    };
    return (
      <div className="pb-3">
        <Button className="w-full" disabled={loading === "yes"} onClick={load}>
          Show earlier messages
        </Button>
        {loading === "failed" && (
          <p role="alert" className="mt-2 text-sm text-medium">
            They could not be loaded. Try again.
          </p>
        )}
      </div>
    );
  }
  if (view.log_started_at === null) return null;
  return (
    <div className="pb-3">
      <p className="text-sm text-muted-foreground">
        Recording started on {date(view.log_started_at)}. What was said before that is only in Discord.
      </p>
      <DiscordLink href={view.thread.discord_url} variant="ghost" className="-ms-3">
        Read the start in Discord
      </DiscordLink>
    </div>
  );
}

function Facts({ view }: { view: ThreadView }) {
  const now = useData().now();
  const { thread, live, items, has_earlier } = view;
  const { cost, branch } = threadFacts(items);
  const facts: [string, string][] = [
    [has_earlier ? "Cost, this part" : "Cost", cost === null ? "Unknown" : dollars(cost)],
    live ? [live.state === "queued" ? "Queued for" : "Running for", minutes(now - live.started_at)] : ["Last activity", when(thread.last_activity_at, now)],
    ["Branch", branch ?? "None"],
  ];
  return (
    <section aria-label="About this session" className="mt-6 border-t pt-4">
      <dl className="grid grid-cols-3 gap-3 text-[0.8125rem]">
        {facts.map(([name, value]) => (
          <div key={name} className="min-w-0">
            <dt className="text-muted-foreground">{name}</dt>
            <dd className="text-medium wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** The family this thread is in, always in reach. Opens the sheet. */
function FamilyStrip({ family, id }: { family: FamilySummary; id: string }) {
  const { parent, counts } = family;
  const size = familySize(family);
  const running = counts.running > 0 && `${counts.running} running`;
  return (
    <a
      href={familyHref(id)}
      className="mx-3 mt-0.5 mb-2 flex min-h-11 items-center gap-2.5 rounded-[0.875rem] bg-card px-3.5 text-sm font-medium text-medium hover:bg-muted"
    >
      <Network aria-hidden className="size-[1.125rem] shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 truncate">
        {parent.id === id ? (
          `${size} ${size === 1 ? "session" : "sessions"} from here`
        ) : (
          <>
            Part of <ProjectName name={parent.repo}>{parent.title}</ProjectName>
          </>
        )}
      </span>
      {running && <span className="shrink-0 text-[0.8125rem] text-muted-foreground tabular-nums">{running}</span>}
      <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
    </a>
  );
}

/** Also there while the messages are not, from what the row said that led here. */
const Header = ({ heading, state, live, later, children }: {
  heading: Heading;
  state: string | null;
  /** Its project has a Live page. */
  live: boolean;
  /** The way to put it off, where that can be done. */
  later?: ReactNode;
  children?: ReactNode;
}) => (
  <TopBar
    repo={heading.repo}
    title={
      <GlidingTitle id={heading.id} on>
        <span className="line-clamp-2 w-fit max-w-full wrap-anywhere">{heading.title}</span>
      </GlidingTitle>
    }
    line={
      state && (
        <span className="inline-flex shrink-0 items-center gap-1.5">
          <StatusIcon status={statusOf(state)} hidden className="size-3.5" />
          {statusOf(state).label}
        </span>
      )
    }
    side={
      <>
        {live && <LiveLink repo={heading.repo} />}
        {later}
      </>
    }
  >
    {children}
  </TopBar>
);

/**
 * The first turn that is drawn whole. The last one is, and it stays that way
 * when others come after it: it must not fold up while somebody reads it.
 */
function useFirstWhole(turns: readonly Turn[]): number {
  const { kept } = usePageMemory();
  const known = turns.findIndex((turn) => turn.key === kept.get("whole"));
  const first = known < 0 ? turns.length - 1 : known;
  const key = turns[first]?.key;
  useEffect(() => {
    if (key !== undefined) kept.set("whole", key);
  }, [kept, key]);
  return first;
}

function Thread({ view, act }: { view: ThreadView; act: Act | null }) {
  const { thread, live, items, actions } = view;
  const acting = useActing(act, actions);
  const turns = groupTurns(items);
  const arrived = useMemo(
    () => new Set(items.flatMap((item) => (item.type === "said" && item.clientId !== null ? [item.clientId] : []))),
    [items],
  );
  const whole = useFirstWhole(turns);
  const last = turns.at(-1);
  // It can have started on an earlier page, and then there is no run to put it with.
  const shown = last?.items.some((item) => item.type === "run" && !isRunOver(item.state));
  // Only the last turn still counts, and only when nothing else here says where to go.
  const elsewhere = thread.state === "waiting" && openPoints(items).length === 0 ? branchButtons(last?.items ?? []) : [];
  const page = (
    <main className="px-4 pt-3">
      {last ? <ThreadStart view={view} /> : <NothingRecorded view={view} />}
      {turns.map((turn, n) =>
        n < whole && !loneNote(turn) ? (
          <OlderTurn key={turn.key} turn={turn} thread={thread} />
        ) : (
          <section key={turn.key} data-spot={turn.key} className="pt-3">
            <h2 className="sr-only">{turnTitle(turn)}</h2>
            <TurnBody turn={turn} open thread={thread} live={turn === last ? live : null} />
          </section>
        ),
      )}
      {live && !shown && (
        <section aria-label="Running" data-spot={LIVE} className="mt-5 overflow-hidden rounded-[1.125rem]">
          <p className="flex gap-3 bg-card p-4 text-[0.9375rem]">
            <StatusIcon status={statusOf(live.state)} />
            <span className="min-w-0 wrap-anywhere">
              <span className="block font-semibold">{live.headline}</span>
              <span className="text-sm text-muted-foreground">{live.activity}</span>
            </span>
          </p>
          <StopRun />
        </section>
      )}
      <OnTheWay
        to={thread.id}
        about={thread}
        discord={thread.discord_url}
        arrived={arrived}
      />
      <BranchCard branch={actions.branch} elsewhere={elsewhere} discordUrl={thread.discord_url} />
      <Facts view={view} />
    </main>
  );
  return <ActingContext value={acting}>{page}</ActingContext>;
}

/** What comes after a question is answered: the same as after a message, once it is certain. */
function useAnswered(about: Heading | null): (at: number | null) => void {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const leave = useLeave();
  const { id, title, repo } = about ?? { id: "", title: "", repo: "" };
  return useCallback(
    (at) => {
      login?.outbox.went({ threadId: id, title, repo, at });
      show({ text: `Sent to ${title}`, href: threadHref(id) });
      leave();
    },
    [login, show, leave, id, title, repo],
  );
}

/** `family` and `picture`: what is open on top of it. */
export function ThreadScreen({ id, family: familyOpen, picture }: { id: string; family: boolean; picture: PicturePlace | null }) {
  const page = usePageMemory();
  const root = useRef<HTMLDivElement>(null);
  const loaded = useThread(id);
  const view = loaded.state === "ready" ? loaded.value : null;
  const heading = view?.thread ?? page.heading;
  const login = use(LoginContext);
  const refresh = view?.refresh;
  const answered = useAnswered(heading);
  const leave = useLeave();
  const later = view?.actions.later;
  const pick = useMemo<Pick | null>(
    () =>
      login &&
      (async (tap, button) => {
        const { at } = await login.pick(id, tap, button).finally(refresh);
        answered(at);
      }),
    [login, id, refresh, answered],
  );
  const act: Act | null = login && ((tap, action, run) => login.act(id, tap, { action, target: run }).finally(refresh));
  useTitle(heading?.title ?? "Thread");
  const newest = useNewest(root, loaded);
  if (loaded.state === "ready" && !view) {
    return (
      <Message title="This thread does not exist">
        <HomeLink />
      </Message>
    );
  }
  return (
    <div ref={root} className="mx-auto flex min-h-dvh max-w-2xl flex-col">
      {heading && (
        <Header
          heading={heading}
          state={view && (view.live?.state ?? view.thread.state)}
          live={view?.live_page ?? false}
          later={
            later && (
              <LaterButton
                session={{ id, title: heading.title, until: later.until }}
                className="-me-2"
                onDone={(until) => until !== null && leave()}
              />
            )
          }
        >
          {view?.family && <FamilyStrip family={view.family} id={id} />}
        </Header>
      )}
      <div className="flex-1">
        <PickContext value={pick}>
          <GalleryContext value={id}>
            <Content loaded={loaded} footer>
              {(value) => value && <Thread view={value} act={act} />}
            </Content>
          </GalleryContext>
        </PickContext>
      </div>
      {view && (
        <Composer
          key={id}
          view={view}
          outdated={loaded.state === "ready" && loaded.outdated}
          floating={<ToNewest {...newest} />}
        />
      )}
      {view?.family && <FamilySheet family={view.family} thread={view.thread} open={familyOpen} />}
      <Viewer threadId={id} items={view?.items ?? []} place={picture} />
    </div>
  );
}
